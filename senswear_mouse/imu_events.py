"""Decode the BHI360 event streams: wrist gestures, motion, wear and activity.

The SensWear firmware forwards every scalar BHI360 virtual sensor on the IMU
gesture characteristic as ``(sensor_id, value)`` and activity-recognition
transitions on the IMU activity characteristic. The sensor IDs below are the
firmware's default event sensors (``bhi360.c``):

==========  =====================================================
Sensor ID   Meaning
==========  =====================================================
142         any motion (low power)
154         wear activity recognition (activity characteristic)
156         wrist gesture detector: 3 shake, 4 flick in, 5 flick out
158         wrist wear (low power wake-up)
159         no motion (low power wake-up)
==========  =====================================================

The functions return small JSON-friendly dictionaries that the engine logs
and the gesture bridge streams to browser games.
"""

from __future__ import annotations

from typing import Any, Optional

from senswear import ActivitySample, ActivityTransition, GestureSample, ImuActivity, ImuGesture

SENSOR_ANY_MOTION = 142
SENSOR_ANY_MOTION_WAKEUP = 143
SENSOR_WEAR_ACTIVITY = 154
SENSOR_WRIST_GESTURE = 156
SENSOR_WRIST_WEAR = 158
SENSOR_NO_MOTION = 159

#: Wrist gestures recognised by the BHI360: (event name, display label).
WRIST_GESTURES: dict[ImuGesture, tuple[str, str]] = {
    ImuGesture.FLICK_IN: ("flick_in", "Flick in"),
    ImuGesture.FLICK_OUT: ("flick_out", "Flick out"),
    ImuGesture.WRIST_SHAKE_JIGGLE: ("shake", "Shake"),
}

#: Other scalar event sensors on the gesture characteristic.
MOTION_EVENTS: dict[int, tuple[str, str]] = {
    SENSOR_ANY_MOTION: ("any_motion", "Any motion"),
    SENSOR_ANY_MOTION_WAKEUP: ("any_motion", "Any motion"),
    SENSOR_NO_MOTION: ("no_motion", "No motion"),
    SENSOR_WRIST_WEAR: ("wrist_wear", "Wrist wear"),
}


def describe_gesture_sample(sample: GestureSample) -> Optional[dict[str, Any]]:
    """Describe a gesture-characteristic sample; ``None`` for "no gesture" frames.

    ``kind`` is ``"gesture"`` for the wrist gesture detector, ``"motion"`` for
    any-motion, no-motion and wrist-wear events, and ``"event"`` for sensor
    IDs this module does not know.
    """

    base = {"sensor_id": sample.sensor_id, "value": sample.gesture, "timestamp_us": sample.timestamp_us}
    if sample.sensor_id == SENSOR_WRIST_GESTURE:
        gesture = sample.gesture_type
        if gesture == ImuGesture.NONE:
            return None
        if isinstance(gesture, ImuGesture) and gesture in WRIST_GESTURES:
            name, label = WRIST_GESTURES[gesture]
            return {"kind": "gesture", "name": name, "label": label, **base}
        return {
            "kind": "gesture",
            "name": f"wrist_gesture_{sample.gesture}",
            "label": f"Wrist gesture {sample.gesture}",
            **base,
        }
    if sample.sensor_id in MOTION_EVENTS:
        name, label = MOTION_EVENTS[sample.sensor_id]
        return {"kind": "motion", "name": name, "label": label, **base}
    return {
        "kind": "event",
        "name": f"sensor_{sample.sensor_id}",
        "label": f"Sensor {sample.sensor_id} = {sample.gesture}",
        **base,
    }


def describe_activity_sample(sample: ActivitySample) -> dict[str, Any]:
    """Describe one activity transition, for example walking started."""

    activity = sample.activity_type
    transition = sample.transition_type
    name = activity.name.lower() if isinstance(activity, ImuActivity) else f"activity_{sample.activity}"
    change = (
        transition.name.lower()
        if isinstance(transition, ActivityTransition)
        else f"transition_{sample.transition}"
    )
    return {
        "kind": "activity",
        "name": name,
        "transition": change,
        "label": f"{name.replace('_', ' ').capitalize()} {change}",
        "sensor_id": sample.sensor_id,
        "value": sample.activity,
        "timestamp_us": sample.timestamp_us,
    }
