"""SensWear Mouse: drive the desktop pointer with a SensWear wearable.

The package turns the SensWear IMU and touch strip into a mouse replacement
using only the public ``senswear`` Python SDK:

* IMU angular rate (or orientation deltas) moves the cursor.
* Touch gestures decoded by the firmware become clicks, double clicks,
  scrolling, drag (click-and-hold) and right click (double-click-and-hold).

Run ``python -m senswear_mouse`` or the ``senswear-mouse`` console script.
"""

__version__ = "0.1.0"
