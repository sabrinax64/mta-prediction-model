"""ArrivalTracker is pure: feed it polls, check the events it emits."""
from backend.truth.tracker import HORIZONS, ArrivalTracker, TrackedStop, TrackedTrain

T0 = 1_793_587_200


def train(trip="079850_1..S15R", status="IN_TRANSIT_TO", vstop=None, vts=None, stops=()):
    return TrackedTrain(
        trip_key=f"2026-11-02:{trip}", trip_id=trip, route_id="1", direction="S",
        status=status, vehicle_stop_id=vstop, vehicle_timestamp=vts,
        stops=[TrackedStop(sid, pred, sched) for sid, pred, sched in stops],
    )


def run_polls(tracker, polls):
    """polls: list of (poll_time, [trains]) -> all events, total dropped."""
    events, dropped, unresolved = [], 0, 0
    for t, trains in polls:
        r = tracker.observe(t, trains)
        events += r.events
        dropped += r.dropped_implausible
        unresolved += r.unresolved
    return events, dropped, unresolved


def test_stopped_at_emits_event_with_vehicle_timestamp():
    tr = ArrivalTracker()
    arrive = T0 + 600
    events, dropped, _ = run_polls(tr, [
        (T0, [train(stops=[("137S", arrive, arrive - 30)])]),
        (T0 + 30, [train(stops=[("137S", arrive + 10, arrive - 30)])]),
        (T0 + 630, [train(status="STOPPED_AT", vstop="137S", vts=arrive + 7,
                          stops=[("137S", arrive + 7, arrive - 30), ("139S", arrive + 200, arrive + 180)])]),
    ])
    assert dropped == 0
    assert len(events) == 1
    e = events[0]
    assert e.stop_id == "137S" and e.actual_source == "stopped_at"
    assert e.actual_arrival == arrive + 7  # vehicle.timestamp, not poll time
    assert e.scheduled_arrival == arrive - 30
    # "last prediction" = the last one made BEFORE the arrival was observed
    assert e.last_predicted_arrival == arrive + 10
    assert e.last_prediction_at == T0 + 30
    assert e.predictions[600] == arrive          # horizon 600 at T0 (exact)
    assert e.predictions[180] is None            # never sampled near 180s


def test_stopped_at_is_emitted_once_even_if_seen_for_several_polls():
    tr = ArrivalTracker()
    arrive = T0 + 300
    stopped = train(status="STOPPED_AT", vstop="137S", vts=arrive, stops=[("137S", arrive, arrive)])
    events, _, _ = run_polls(tr, [
        (T0, [train(stops=[("137S", arrive, arrive)])]),
        (T0 + 300, [stopped]),
        (T0 + 330, [stopped]),
        (T0 + 360, [stopped]),
    ])
    assert len(events) == 1


def test_inferred_when_stop_drops_off_without_stopped_at():
    tr = ArrivalTracker()
    arrive = T0 + 100
    events, dropped, unresolved = run_polls(tr, [
        (T0, [train(stops=[("137S", arrive, arrive - 10), ("139S", arrive + 200, arrive + 190)])]),
        (T0 + 30, [train(stops=[("137S", arrive + 5, arrive - 10), ("139S", arrive + 200, arrive + 190)])]),
        # 137S gone from the list, train now heading to 139S
        (T0 + 120, [train(stops=[("139S", arrive + 210, arrive + 190)])]),
    ])
    assert dropped == 0 and unresolved == 0
    assert len(events) == 1
    e = events[0]
    assert e.stop_id == "137S" and e.actual_source == "inferred"
    assert e.actual_arrival == arrive + 5  # best estimate = last prediction
    # at T0+30 the horizon was (arrive+5) - (T0+30) = 75; |75-60| = 15 is
    # exactly on the tolerance boundary -> bucketed under 60
    assert e.predictions[60] == arrive + 5
    assert e.predictions[180] is None


def test_horizon_bucketing_keeps_most_recent_within_tolerance():
    tr = ArrivalTracker()
    arrive = T0 + 1200
    polls = []
    # poll every 30s from T0; horizon shrinks 1200, 1170, 1140, ...
    for k in range(0, 41):
        t = T0 + 30 * k
        pred = arrive + k  # prediction drifts 1s later per poll
        polls.append((t, [train(stops=[("137S", pred, arrive)])]))
    polls.append((T0 + 1260, [train(status="STOPPED_AT", vstop="137S", vts=arrive + 40, stops=[("137S", arrive + 40, arrive)])]))
    events, _, _ = run_polls(tr, polls)
    assert len(events) == 1
    p = events[0].predictions
    assert set(p) == set(HORIZONS)
    # horizon h is hit at k where (arrive + k) - (T0 + 30k) within 15 of h ->
    # 1200 - 29k ~ h. For h=1200 only k=0 qualifies (horizon exactly 1200).
    assert p[1200] == arrive + 0
    # for h=600: k=20 gives horizon 1200-580=620 (|20|>15), k=21 gives 591 (|9| ok)
    assert p[600] == arrive + 21
    for h in HORIZONS:
        assert p[h] is not None


def test_implausible_stopped_at_is_dropped_and_counted():
    tr = ArrivalTracker()
    arrive = T0 + 300
    events, dropped, _ = run_polls(tr, [
        (T0, [train(stops=[("137S", arrive, arrive)])]),
        # vehicle claims it stopped there 45 minutes after the last prediction
        (T0 + 3000, [train(status="STOPPED_AT", vstop="137S", vts=arrive + 45 * 60, stops=[("137S", arrive + 45 * 60, arrive)])]),
    ])
    assert events == [] and dropped == 1
    assert tr.dropped_implausible == 1


def test_stop_vanishing_before_it_was_due_is_unresolved_not_an_event():
    # A stop disappears from the list while still 10 minutes out: skipped or
    # rerouted; we do not know when (if) the train got there.
    tr = ArrivalTracker()
    events, dropped, unresolved = run_polls(tr, [
        (T0, [train(stops=[("137S", T0 + 600, T0 + 600), ("139S", T0 + 800, T0 + 800)])]),
        (T0 + 30, [train(stops=[("139S", T0 + 800, T0 + 800)])]),
    ])
    assert events == [] and dropped == 0 and unresolved == 1


def test_trip_leaving_feed_finalizes_due_stops_as_inferred():
    tr = ArrivalTracker(expire_after=180)
    last = T0 + 60
    events, _, unresolved = run_polls(tr, [
        (T0, [train(stops=[("140S", last, last), ("ZZZS", T0 + 3600, T0 + 3600)])]),
        (T0 + 30, [train(stops=[("140S", last, last), ("ZZZS", T0 + 3600, T0 + 3600)])]),
        (T0 + 60, []),     # trip gone
        (T0 + 90, []),
        (T0 + 300, []),    # > expire_after since last seen -> finalize
    ])
    assert len(events) == 1
    assert events[0].stop_id == "140S" and events[0].actual_source == "inferred"
    assert unresolved == 1  # ZZZS was an hour out; nothing to say about it
    assert tr.tracked_trips == 0


def test_no_event_when_train_is_first_seen_already_stopped():
    tr = ArrivalTracker()
    events, dropped, _ = run_polls(tr, [
        (T0, [train(status="STOPPED_AT", vstop="137S", vts=T0 - 5, stops=[("137S", T0 - 5, T0 - 60)])]),
    ])
    assert events == [] and dropped == 0


def test_stopped_at_without_vehicle_timestamp_uses_poll_time():
    tr = ArrivalTracker()
    events, _, _ = run_polls(tr, [
        (T0, [train(stops=[("137S", T0 + 40, T0 + 40)])]),
        (T0 + 30, [train(status="STOPPED_AT", vstop="137S", vts=None, stops=[("137S", T0 + 40, T0 + 40)])]),
    ])
    assert len(events) == 1 and events[0].actual_arrival == T0 + 30


def test_events_carry_route_and_direction():
    tr = ArrivalTracker()
    events, _, _ = run_polls(tr, [
        (T0, [train(stops=[("137S", T0 + 40, None)])]),
        (T0 + 30, [train(status="STOPPED_AT", vstop="137S", vts=T0 + 38, stops=[("137S", T0 + 38, None)])]),
    ])
    e = events[0]
    assert (e.route_id, e.direction, e.trip_id) == ("1", "S", "079850_1..S15R")
    assert e.scheduled_arrival is None
    assert e.n_observations == 1
