# Minimal setup commands (same-Wi-Fi end-to-end test)

Use this file for the requested test: `docs/MINIMAL_DEPLOY_COMMANDS_SAME_WIFI.md`

Important:
- No hardcoded screen/boat IPs in app configs (auto-discovery is used).
- Do not run with `--simulate` for real GPS/ESC tests.
- Camera is skipped (optional); mission/arm/start still works.
- Hotspot scripts (`setup_hotspot.sh`, `setup_network.sh`) are legacy/optional and not required for same-Wi-Fi testing.
