# Flutter Audit — PFA-Dialyse

Date: 2026-12-04
Stack: Flutter 3.44.8 (stable), Dart 3.12.2, Riverpod, Dio, go_router.

---

## 1. Verdict

| Check | Result |
|---|---|
| `flutter analyze` | **No issues found** (1.2 s, current tree) |
| `flutter test` | **31 / 31 passed** (3 s) |
| Dart source files under `lib/` | 122 |
| Test files | 11 |
| Static analysis errors/warnings | 0 |
| Device / emulator E2E | not run |
| Release build | not run |

The mobile codebase is clean under the analyzer and its unit/widget suite passes.

---

## 2. Architecture

Feature-first layout:

```
lib/
  core/
    config/api_endpoints.dart
    constants/app_colors.dart
    network/api_client.dart, api_exception.dart, http adapters
    routes/app_router.dart, route_permissions.dart
    storage/secure_storage_service.dart
    theme/app_theme.dart
    widgets/ (shell, buttons, fields, cards, page states)
  features/
    authentication/  login, auth provider/repository/datasource
    dashboard/       KPIs
    monitoring/      live dashboard, measurement panel, alerts card, history
    alerts_history/  alert list + guidance entity
    patients/        list, detail, sessions, write payloads
    machines/        list, detail, config, form
    devices/         device/Raspberry Pi assignment
    staff/           doctors/nurses
    profile/         profile update payloads
    seances/         session detail
    seances_history/ session history
    surveillance/    live monitoring model
```

Each feature follows data → domain → presentation, with Riverpod providers. `freezed` / `json_serializable`
tooling is declared; `build_runner` is available for code generation.

### Dependencies (runtime)

`flutter_riverpod`, `riverpod_annotation`, `dio`, `go_router`, `flutter_secure_storage`,
`shared_preferences`, `get_it`, `freezed_annotation`, `json_annotation`, `fl_chart`,
`google_fonts`, `intl`, `cupertino_icons`.

### Networking

`lib/core/config/api_endpoints.dart` centralises Django API paths. `api_client.dart` wraps Dio with
error mapping (`api_exception.dart`). Tokens are stored with `flutter_secure_storage`; non-sensitive
state uses `shared_preferences`.

### Routing and permissions

`go_router` with `route_permissions.dart` gate routes by role. `app_shell.dart` provides the
authenticated shell; `forbidden_page.dart` handles unauthorized access.

---

## 3. Test suite

Command:

```powershell
cd app/mobile
flutter test
```

Result:

```text
00:03 +31: All tests passed!
```

Test files (11):

```
test/widget_test.dart
test/features/alerts_history/alert_guidance_test.dart
test/features/machines/machine_model_test.dart
test/features/machines/machine_write_test.dart
test/features/monitoring/monitoring_model_test.dart
test/features/patients/patient_model_test.dart
test/features/patients/patient_write_model_test.dart
test/features/profile/profile_payload_test.dart
test/features/seances/seance_detail_model_test.dart
test/features/staff/staff_model_test.dart
test/features/surveillance/live_monitoring_model_test.dart
```

Coverage includes:

- patient/machine/session/staff model parsing, including missing fields;
- write payload field names matching the Django API;
- live monitoring payload (sessions, alerts, last update, safe defaults);
- alert tier mapping (second-tier levels treated as warnings);
- widget rendering: patient card, em-dash for missing phone, status badge.

---

## 4. Analysis

Command:

```powershell
cd app/mobile
flutter analyze
```

Result on the current tree:

```text
Analyzing mobile...
No issues found! (ran in 1.2s)
```

An older saved log (`flutter_analyze_final.log`) reported one `deprecated_member_use` info in
`devices_page.dart`; the current code already uses `initialValue`, and the fresh run is clean.

---

## 5. API compatibility

The app targets the same Django API documented in `BACKEND_AUDIT.md`:

- auth: login/logout/profile;
- patients, machines, sessions, staff, dashboard;
- alerts and alert guidance/explanation;
- monitoring live and surveillance.

Model tests lock the JSON field names, which protects against accidental API renames. The app does
not call the AI service directly; it consumes Django endpoints, so provider secrets stay server-side.

---

## 6. What was not verified

- No `integration_test/` directory exists; no device/emulator end-to-end run.
- No release APK/IPA/web build was produced during this audit.
- No offline behaviour or reconnect stress test.
- No accessibility or localization audit beyond model/UI tests.
- No real backend was attached during the Flutter test run (pure Dart model/widget tests).

These are coverage gaps, not observed failures.

---

## 7. Recommendations

1. Add `integration_test` for login → dashboard → monitoring against a seeded backend.
2. Add a CI job running `flutter analyze` and `flutter test`.
3. Build at least one release target (e.g. `flutter build apk --debug` or `flutter build web`).
4. Add a test that asserts `api_endpoints.dart` paths exist in Django's URLconf.
5. Test offline/retry behaviour of the Dio client.

---

## 8. Reproduce

```powershell
cd app/mobile
flutter analyze
flutter test
```

Evidence: `artifacts/flutter_test_20261204.log`, `flutter_analyze_current.log`.
