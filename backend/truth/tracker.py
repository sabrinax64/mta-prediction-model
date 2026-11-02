"""Ground truth: remember MTA's predictions per (trip, stop, horizon) and emit
one ArrivalEvent when the train actually arrives (docs/mvp-contract.md,
"Ground truth + evaluation record").

Pure and clock-free: `observe(poll_time, trains)` is the only entry point, so
the same class can be replayed over archived feeds later.

Per (trip, stop) we keep, for each horizon bucket h in HORIZONS, the most
recent prediction whose horizon (predicted_arrival - poll_time) fell within
+-TOLERANCE of h, plus the very last prediction seen.

Arrival detection:
- vehicle entity reports STOPPED_AT the stop -> actual_source='stopped_at',
  time = vehicle.timestamp at the first such observation.
- the stop drops off the train's update list without ever having been seen
  STOPPED_AT (30s polling can miss short dwells) -> actual_source='inferred',
  time = the last prediction, provided the train should have arrived by now.
- a trip that vanishes from the feed is finalized after EXPIRE_AFTER seconds:
  stops it was about to reach become 'inferred'; the rest are unresolved.
Events whose actual is > MAX_ABS_ERROR from the last prediction are dropped
and counted (`dropped_implausible`), never stored.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

HORIZONS: Tuple[int, ...] = (60, 180, 300, 600, 900, 1200)
TOLERANCE = 15
MAX_ABS_ERROR = 30 * 60      # actual vs last prediction
EXPIRE_AFTER = 180           # seconds unseen before a trip is finalized
ARRIVAL_GRACE = 60           # inferred: last prediction may be this far in the future


@dataclass(frozen=True)
class TrackedStop:
    stop_id: str
    predicted_arrival: int
    scheduled_arrival: Optional[int] = None


@dataclass(frozen=True)
class TrackedTrain:
    trip_key: str
    trip_id: str
    route_id: str
    direction: str
    status: str                       # STOPPED_AT | INCOMING_AT | IN_TRANSIT_TO | UNKNOWN
    vehicle_stop_id: Optional[str]
    vehicle_timestamp: Optional[int]
    stops: Sequence[TrackedStop]      # non-stale predictions, next stop first


@dataclass
class ArrivalEvent:
    trip_key: str
    trip_id: str
    route_id: str
    direction: str
    stop_id: str
    scheduled_arrival: Optional[int]
    actual_arrival: int
    actual_source: str                # 'stopped_at' | 'inferred'
    predictions: Dict[int, Optional[int]]  # horizon -> predicted_arrival
    last_predicted_arrival: int
    last_prediction_at: int
    n_observations: int


@dataclass
class _StopState:
    scheduled: Optional[int] = None
    preds: Dict[int, int] = field(default_factory=dict)
    last_pred: Optional[int] = None
    last_pred_at: Optional[int] = None
    n_obs: int = 0


@dataclass
class _TripState:
    trip_key: str
    trip_id: str
    route_id: str
    direction: str
    last_seen: int
    stops: Dict[str, _StopState] = field(default_factory=dict)
    done: set = field(default_factory=set)


@dataclass
class TrackerResult:
    events: List[ArrivalEvent] = field(default_factory=list)
    dropped_implausible: int = 0
    unresolved: int = 0


class ArrivalTracker:
    def __init__(
        self,
        horizons: Sequence[int] = HORIZONS,
        tolerance: int = TOLERANCE,
        max_abs_error: int = MAX_ABS_ERROR,
        expire_after: int = EXPIRE_AFTER,
        arrival_grace: int = ARRIVAL_GRACE,
    ) -> None:
        self.horizons = tuple(horizons)
        self.tolerance = tolerance
        self.max_abs_error = max_abs_error
        self.expire_after = expire_after
        self.arrival_grace = arrival_grace
        self._trips: Dict[str, _TripState] = {}
        self.events_emitted = 0
        self.dropped_implausible = 0
        self.unresolved = 0

    # -- stats ---------------------------------------------------------------
    @property
    def tracked_trips(self) -> int:
        return len(self._trips)

    @property
    def tracked_stops(self) -> int:
        return sum(len(t.stops) - len(t.done & set(t.stops)) for t in self._trips.values())

    # -- main entry point ----------------------------------------------------
    def observe(self, poll_time: int, trains: Iterable[TrackedTrain]) -> TrackerResult:
        result = TrackerResult()
        seen = set()
        for train in trains:
            seen.add(train.trip_key)
            ts = self._trips.get(train.trip_key)
            if ts is None:
                ts = _TripState(train.trip_key, train.trip_id, train.route_id, train.direction, poll_time)
                self._trips[train.trip_key] = ts
            ts.last_seen = poll_time
            if train.direction != "?":
                ts.direction = train.direction

            current_ids = [s.stop_id for s in train.stops]

            # 1. ground truth from the vehicle entity
            if train.status == "STOPPED_AT" and train.vehicle_stop_id:
                sid = train.vehicle_stop_id
                if sid not in ts.done:
                    actual = train.vehicle_timestamp or poll_time
                    st = ts.stops.get(sid)
                    if st is not None and st.last_pred is not None:
                        self._emit(result, ts, sid, st, actual, "stopped_at", poll_time)
                    ts.done.add(sid)

            # 2. stops that dropped off the list without a STOPPED_AT sighting
            for sid, st in list(ts.stops.items()):
                if sid in ts.done or sid in current_ids:
                    continue
                self._infer(result, ts, sid, st, poll_time)
                ts.done.add(sid)

            # 3. record this poll's predictions
            for s in train.stops:
                if s.stop_id in ts.done:
                    continue
                st = ts.stops.get(s.stop_id)
                if st is None:
                    st = _StopState()
                    ts.stops[s.stop_id] = st
                if s.scheduled_arrival is not None:
                    st.scheduled = s.scheduled_arrival
                horizon = s.predicted_arrival - poll_time
                for h in self.horizons:
                    if abs(horizon - h) <= self.tolerance:
                        st.preds[h] = s.predicted_arrival
                st.last_pred = s.predicted_arrival
                st.last_pred_at = poll_time
                st.n_obs += 1

        # 4. finalize trips that left the feed
        for key, ts in list(self._trips.items()):
            if key in seen or poll_time - ts.last_seen <= self.expire_after:
                continue
            for sid, st in ts.stops.items():
                if sid in ts.done:
                    continue
                # Use the moment the trip was last seen as the reference: the
                # train reached stops it was about to reach, not ones far out.
                self._infer(result, ts, sid, st, ts.last_seen + self.expire_after)
            del self._trips[key]

        self.events_emitted += len(result.events)
        self.dropped_implausible += result.dropped_implausible
        self.unresolved += result.unresolved
        return result

    # -- helpers -------------------------------------------------------------
    def _infer(self, result: TrackerResult, ts: _TripState, sid: str, st: _StopState, ref_time: int) -> None:
        if st.last_pred is None:
            result.unresolved += 1
            return
        # The train should have been due by now (within grace) -- otherwise
        # the stop was skipped/rerouted and we have no idea when it arrived.
        if st.last_pred > ref_time + self.arrival_grace or ref_time - st.last_pred > self.max_abs_error:
            result.unresolved += 1
            return
        self._emit(result, ts, sid, st, st.last_pred, "inferred", ref_time)

    def _emit(
        self,
        result: TrackerResult,
        ts: _TripState,
        sid: str,
        st: _StopState,
        actual: int,
        source: str,
        poll_time: int,
    ) -> None:
        assert st.last_pred is not None
        if abs(actual - st.last_pred) > self.max_abs_error or actual > poll_time + self.arrival_grace:
            result.dropped_implausible += 1
            return
        result.events.append(
            ArrivalEvent(
                trip_key=ts.trip_key,
                trip_id=ts.trip_id,
                route_id=ts.route_id,
                direction=ts.direction,
                stop_id=sid,
                scheduled_arrival=st.scheduled,
                actual_arrival=int(actual),
                actual_source=source,
                predictions={h: st.preds.get(h) for h in self.horizons},
                last_predicted_arrival=st.last_pred,
                last_prediction_at=st.last_pred_at or poll_time,
                n_observations=st.n_obs,
            )
        )
