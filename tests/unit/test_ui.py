import time

from usv.ui import HeadlessUI, MissionDisplayState, TerminalUI, UIDispatcher


def test_headless_ui_renders_and_tracks_count():
    ui = HeadlessUI()
    st = MissionDisplayState(
        mission_state="RUNNING", current_waypoint=3, total_waypoints=10
    )
    ui.render(st)
    assert ui.render_count == 1
    assert ui.latest is not None
    assert ui.latest.mission_state == "RUNNING"
    assert ui.latest.current_waypoint == 3


def test_display_state_to_dict():
    st = MissionDisplayState(latitude=37.0, longitude=-122.0)
    d = st.to_dict()
    assert d["latitude"] == 37.0
    assert d["longitude"] == -122.0
    assert "mission_state" in d


def test_changes_to_display_state_are_isolated():
    a = MissionDisplayState()
    b = MissionDisplayState(mission_state="RUNNING")
    assert a.mission_state == "INIT"
    assert b.mission_state == "RUNNING"


def test_terminal_ui_log_callback():
    lines = []
    ui = TerminalUI(print_output=True, log_callback=lines.append)
    ui.render(
        MissionDisplayState(
            mission_state="RUNNING", current_waypoint=1, total_waypoints=5
        )
    )
    assert len(lines) > 0
    assert any("WP 1/5" in l for l in lines)


def test_ui_dispatcher_background_updates():
    rendered = []
    ui = HeadlessUI(log_callback=rendered.append)
    state = {"n": 0}

    def provider():
        state["n"] += 1
        return MissionDisplayState(mission_state="RUNNING")

    d = UIDispatcher(renderers=[ui], state_provider=provider, refresh_rate_hz=50.0)
    d.start()
    time.sleep(0.2)
    d.stop()
    assert ui.render_count > 0
    assert state["n"] > 0


def test_ui_dispatcher_no_renderers_noop():
    d = UIDispatcher(renderers=[], state_provider=lambda: MissionDisplayState())
    d.start()  # should not raise / start thread
    d.stop()
