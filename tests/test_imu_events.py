"""Decoding of the BHI360 event streams."""

from __future__ import annotations

from senswear import ActivitySample, GestureSample

from senswear_mouse.imu_events import describe_activity_sample, describe_gesture_sample


def test_wrist_gestures():
    names = {value: describe_gesture_sample(GestureSample(1, 156, value))["name"] for value in (3, 4, 5)}
    assert names == {3: "shake", 4: "flick_in", 5: "flick_out"}
    flick = describe_gesture_sample(GestureSample(123, 156, 5))
    assert flick == {
        "kind": "gesture",
        "name": "flick_out",
        "label": "Flick out",
        "sensor_id": 156,
        "value": 5,
        "timestamp_us": 123,
    }


def test_no_gesture_and_unknown_gesture_values():
    assert describe_gesture_sample(GestureSample(1, 156, 0)) is None
    odd = describe_gesture_sample(GestureSample(1, 156, 9))
    assert odd["kind"] == "gesture" and odd["name"] == "wrist_gesture_9"


def test_motion_wear_and_unknown_sensors():
    assert describe_gesture_sample(GestureSample(1, 142, 1))["name"] == "any_motion"
    assert describe_gesture_sample(GestureSample(1, 159, 1))["name"] == "no_motion"
    assert describe_gesture_sample(GestureSample(1, 158, 1))["name"] == "wrist_wear"
    assert describe_gesture_sample(GestureSample(1, 142, 1))["kind"] == "motion"
    other = describe_gesture_sample(GestureSample(1, 77, 2))
    assert other["kind"] == "event" and other["label"] == "Sensor 77 = 2"


def test_activity_transitions():
    walking = describe_activity_sample(ActivitySample(9, 154, 1, 1))
    assert walking["kind"] == "activity"
    assert (walking["name"], walking["transition"], walking["label"]) == ("walking", "started", "Walking started")
    still = describe_activity_sample(ActivitySample(9, 154, 0, 0))
    assert still["label"] == "Still ended"
    unknown = describe_activity_sample(ActivitySample(9, 154, 42, 7))
    assert unknown["name"] == "activity_42" and unknown["transition"] == "transition_7"
