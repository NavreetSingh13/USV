"""Screen-Pi kiosk: the display, input and failsafe layer.

This package sits *on top of* the existing ``ground_station`` console. It adds
the things a screen Pi bolted into a boat console needs and a desktop console
does not: a fullscreen undecorated window, a deliberate arming gesture,
physical emergency buttons, self-monitoring for its own thermal and storage
problems, and a way to notice it has frozen.

It does not duplicate any of the console. Telemetry, commands, video, mission
transfer, recording, the map and the event log all remain in ``gs``.

Importing this package pulls in nothing. The submodules import ``gs`` — they
are a layer above the console, and the deployment bundle always contains both
— but a bare ``import kiosk`` costs nothing, so the config loader can be used
on a laptop with no console and no display.
"""
