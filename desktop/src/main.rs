#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use reqwest::blocking::Client;
use serde::Serialize;
use serde_json::{json, Value};
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};
use url::Url;

#[derive(Clone, Serialize)]
struct PublicStatus {
    phase: String,
    error: Option<String>,
    log_path: String,
}

struct Inner {
    phase: String,
    error: Option<String>,
    log_path: PathBuf,
    url: Option<Url>,
    token: String,
    child: Option<Child>,
    stdin: Option<ChildStdin>,
    generation: u64,
    close_requested: bool,
}

#[derive(Clone)]
struct Desktop(Arc<Mutex<Inner>>);

impl Desktop {
    fn lock(&self) -> std::sync::MutexGuard<'_, Inner> {
        self.0
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }
    fn status(&self) -> PublicStatus {
        let inner = self.lock();
        PublicStatus {
            phase: inner.phase.clone(),
            error: inner.error.clone(),
            log_path: inner.log_path.display().to_string(),
        }
    }
    fn connection(&self) -> Result<(Url, String), String> {
        let inner = self.lock();
        if inner.phase != "ready" {
            return Err("Explorer is not ready yet. Try again in a moment.".into());
        }
        Ok((
            inner
                .url
                .clone()
                .ok_or("The local service has no address.")?,
            inner.token.clone(),
        ))
    }
}

fn startup_url() -> Url {
    // Tauri uses an HTTP custom-protocol workaround on WebView2. Navigating
    // back to a literal tauri:// URL there would leave the closing UI blank.
    Url::parse(if cfg!(windows) {
        "http://tauri.localhost/index.html"
    } else {
        "tauri://localhost/index.html"
    })
    .expect("fixed startup URL")
}

fn is_startup_url(url: &Url) -> bool {
    let expected = startup_url();
    url.scheme() == expected.scheme()
        && url.host_str() == expected.host_str()
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
}

fn is_backend_url(url: &Url, expected: &Url) -> bool {
    url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && url.port() == expected.port()
        && url.username().is_empty()
        && url.password().is_none()
}

fn parse_ready_url(text: &str) -> Result<Url, String> {
    let url = Url::parse(text).map_err(|_| "The bundled service reported an invalid address.")?;
    if url.scheme() != "http"
        || url.host_str() != Some("127.0.0.1")
        || url.port().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.path() != "/"
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err("The bundled service did not report a local address.".into());
    }
    Ok(url)
}

fn check_window(
    window: &WebviewWindow,
    state: &Desktop,
    startup_allowed: bool,
) -> Result<(), String> {
    if window.label() != "main" {
        return Err("This operation is restricted to the Explorer window.".into());
    }
    let actual = window
        .url()
        .map_err(|_| "The Explorer window is unavailable.")?;
    if startup_allowed && is_startup_url(&actual) {
        return Ok(());
    }
    let expected = state.lock().url.clone();
    if expected.is_some_and(|url| is_backend_url(&actual, &url)) {
        Ok(())
    } else {
        Err("This operation is restricted to the local Explorer workspace.".into())
    }
}

fn client(timeout: Duration) -> Result<Client, String> {
    Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(timeout)
        .build()
        .map_err(|_| "The local connection could not be prepared.".into())
}

fn json_response(response: reqwest::blocking::Response) -> Result<Value, String> {
    let status = response.status();
    let body: Value = response
        .json()
        .map_err(|_| "The local service returned an unreadable response.")?;
    if !status.is_success() {
        return Err(body
            .get("detail")
            .and_then(Value::as_str)
            .unwrap_or("The local operation could not be completed.")
            .to_string());
    }
    Ok(body)
}

fn log_line(state: &Desktop, line: &str) {
    let inner = state.lock();
    let text = if inner.token.is_empty() {
        line.to_string()
    } else {
        line.replace(&inner.token, "[redacted]")
    };
    if let Ok(mut file) = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&inner.log_path)
    {
        let _ = writeln!(file, "{}", text);
    }
}

fn show_startup(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.navigate(startup_url());
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn fail(app: &AppHandle, generation: u64, message: String) {
    let state = app.state::<Desktop>();
    {
        let mut inner = state.lock();
        if inner.generation != generation || inner.phase == "closing" {
            return;
        }
        inner.phase = "failed".into();
        inner.error = Some(message);
    }
    show_startup(app);
}

fn request_shutdown(state: &Desktop) {
    let mut inner = state.lock();
    if let Some(input) = inner.stdin.as_mut() {
        let _ = writeln!(input, "{}", json!({"command":"shutdown"}));
        let _ = input.flush();
    }
    // EOF is a second shutdown signal if the child has not read the command.
    inner.stdin.take();
}

fn start_backend(app: &AppHandle) -> Result<(), String> {
    let state = app.state::<Desktop>().inner().clone();
    let generation;
    let token: String = rand::random::<[u8; 32]>()
        .iter()
        .map(|value| format!("{value:02x}"))
        .collect();
    {
        let mut inner = state.lock();
        if inner.child.is_some() {
            return Err(
                "The previous service is still stopping. Wait a moment, then try again.".into(),
            );
        }
        inner.generation += 1;
        generation = inner.generation;
        inner.phase = "starting".into();
        inner.error = None;
        inner.url = None;
        inner.token = token.clone();
        inner.close_requested = false;
    }
    let executable = if cfg!(windows) {
        "ias-backend.exe"
    } else {
        "ias-backend"
    };
    let mut backend = app
        .path()
        .resource_dir()
        .map_err(|_| "The application resources are unavailable.")?
        .join("backend")
        .join(executable);
    if cfg!(debug_assertions) && !backend.is_file() {
        backend = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("runtime/backend")
            .join(executable);
    }
    if !backend.is_file() {
        let message = "The bundled archive service is missing. Reinstall IAS Explorer from a complete application bundle.".to_string();
        fail(app, generation, message.clone());
        return Err(message);
    }
    let mut command = Command::new(&backend);
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    // Python paths and virtual environments on the launching computer must not
    // influence the frozen service. Its interpreter and dependencies are bundled.
    command
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .env_remove("VIRTUAL_ENV");
    let mut child = command.spawn().map_err(|_| {
        "The bundled service could not start. Check the diagnostic log or reinstall the app."
            .to_string()
    })?;
    let mut input = child
        .stdin
        .take()
        .ok_or("The bundled service input is unavailable.")?;
    let output = child
        .stdout
        .take()
        .ok_or("The bundled service output is unavailable.")?;
    let errors = child
        .stderr
        .take()
        .ok_or("The bundled service diagnostics are unavailable.")?;
    let mut init = json!({"protocol_version":1,"token":token});
    if let Some(workspace) = std::env::var_os("IAS_DESKTOP_WORKSPACE")
        .or_else(|| std::env::var_os("TAS_DESKTOP_WORKSPACE"))
    {
        init["workspace"] = json!(workspace.to_string_lossy());
    }
    writeln!(input, "{init}")
        .and_then(|_| input.flush())
        .map_err(|_| "The bundled service could not be initialized.")?;
    {
        let mut inner = state.lock();
        inner.child = Some(child);
        inner.stdin = Some(input);
    }
    let stderr_state = state.clone();
    thread::spawn(move || {
        for line in BufReader::new(errors).lines().map_while(Result::ok) {
            log_line(&stderr_state, &line);
        }
    });
    let reader_app = app.clone();
    let reader_state = state.clone();
    thread::spawn(move || {
        for line in BufReader::new(output).lines().map_while(Result::ok) {
            let Ok(event) = serde_json::from_str::<Value>(&line) else {
                log_line(&reader_state, &line);
                continue;
            };
            if event.get("event").and_then(Value::as_str) == Some("error") {
                fail(
                    &reader_app,
                    generation,
                    event
                        .get("message")
                        .and_then(Value::as_str)
                        .unwrap_or("The bundled service could not open this workspace.")
                        .to_string(),
                );
                continue;
            }
            if event.get("event").and_then(Value::as_str) != Some("ready") {
                continue;
            }
            if event.get("protocol_version").and_then(Value::as_u64) != Some(1) {
                fail(
                    &reader_app,
                    generation,
                    "The desktop app and archive service versions do not match.".into(),
                );
                request_shutdown(&reader_state);
                continue;
            }
            let ready = event
                .get("url")
                .and_then(Value::as_str)
                .ok_or("Missing service address")
                .and_then(|value| {
                    parse_ready_url(value).map_err(|_| "Invalid local service address")
                });
            match ready {
                Ok(url) => {
                    let verified = client(Duration::from_secs(10)).and_then(|http| {
                        let endpoint = url
                            .join("/__desktop__/status")
                            .map_err(|_| "Invalid service address")?;
                        let response = http
                            .get(endpoint)
                            .bearer_auth(&token)
                            .send()
                            .map_err(|_| "The bundled service did not become ready.")?;
                        json_response(response)
                    });
                    if verified.is_err() {
                        fail(
                            &reader_app,
                            generation,
                            "The bundled service could not complete its startup check.".into(),
                        );
                        request_shutdown(&reader_state);
                        continue;
                    }
                    let mut inner = reader_state.lock();
                    if inner.generation != generation || inner.phase != "starting" {
                        continue;
                    }
                    inner.url = Some(url.clone());
                    inner.phase = "ready".into();
                    drop(inner);
                    let mut session = url
                        .join("/__desktop__/session")
                        .expect("fixed session path");
                    session.query_pairs_mut().append_pair("token", &token);
                    if let Some(window) = reader_app.get_webview_window("main") {
                        if window.navigate(session).is_err() {
                            fail(
                                &reader_app,
                                generation,
                                "The application window could not open the workspace. Try again."
                                    .into(),
                            );
                            request_shutdown(&reader_state);
                        }
                    }
                }
                Err(_) => {
                    fail(
                        &reader_app,
                        generation,
                        "The bundled service reported an invalid local address.".into(),
                    );
                    request_shutdown(&reader_state);
                }
            }
        }
    });
    let monitor_app = app.clone();
    thread::spawn(move || {
        let began = Instant::now();
        loop {
            thread::sleep(Duration::from_millis(200));
            let mut inner = state.lock();
            if inner.generation != generation {
                break;
            }
            let exited = inner
                .child
                .as_mut()
                .and_then(|child| child.try_wait().ok())
                .flatten();
            if let Some(status) = exited {
                inner.child.take();
                inner.stdin.take();
                let closing = inner.phase == "closing";
                let already_failed = inner.phase == "failed";
                drop(inner);
                if closing {
                    monitor_app.exit(0);
                } else if !already_failed {
                    fail(&monitor_app, generation, format!("The archive service stopped ({}). Your archives remain on disk. Try again to reopen the workspace.", status));
                }
                break;
            }
            if inner.phase == "starting" && began.elapsed() > Duration::from_secs(60) {
                drop(inner);
                fail(&monitor_app, generation, "The archive service took too long to start. Check the diagnostic log, then try again.".into());
                request_shutdown(&state);
            }
        }
    });
    Ok(())
}

#[tauri::command]
fn desktop_status(
    window: WebviewWindow,
    state: tauri::State<'_, Desktop>,
) -> Result<PublicStatus, String> {
    check_window(&window, &state, true)?;
    Ok(state.status())
}

#[tauri::command]
fn desktop_retry(
    app: AppHandle,
    window: WebviewWindow,
    state: tauri::State<'_, Desktop>,
) -> Result<(), String> {
    check_window(&window, &state, true)?;
    if state.lock().phase != "failed" {
        return Err("Explorer is already starting or running.".into());
    }
    start_backend(&app).inspect_err(|error| {
        let generation = state.lock().generation;
        fail(&app, generation, error.clone());
    })
}

#[tauri::command]
async fn desktop_choose_folder(
    app: AppHandle,
    window: WebviewWindow,
    state: tauri::State<'_, Desktop>,
    kind: String,
) -> Result<Value, String> {
    check_window(&window, &state, false)?;
    if kind != "archives" && kind != "imports" {
        return Err("Choose an archives or source-data folder.".into());
    }
    let (url, token) = state.connection()?;
    tauri::async_runtime::spawn_blocking(move || {
        let title = if kind == "archives" {
            "Choose IAS archives folder"
        } else {
            "Choose source logs folder"
        };
        let selected = app.dialog().file().set_title(title).blocking_pick_folder();
        let http = client(Duration::from_secs(15))?;
        match selected {
            Some(path) => {
                let path = path
                    .into_path()
                    .map_err(|_| "Choose a local data folder.")?;
                let response = http
                    .post(
                        url.join("/__desktop__/workspace/folder")
                            .map_err(|_| "Invalid service address")?,
                    )
                    .bearer_auth(&token)
                    .json(&json!({"kind":kind,"path":path}))
                    .send()
                    .map_err(|_| "Explorer could not change its data folder.")?;
                json_response(response)
            }
            None => {
                let response = http
                    .get(
                        url.join("/api/ias/workspace")
                            .map_err(|_| "Invalid service address")?,
                    )
                    .bearer_auth(&token)
                    .send()
                    .map_err(|_| "Explorer could not read its current folders.")?;
                let mut value = json_response(response)?;
                value["cancelled"] = json!(true);
                Ok(value)
            }
        }
    })
    .await
    .map_err(|_| "The folder chooser could not finish.")?
}

fn valid_id(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 128
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
}

#[tauri::command]
async fn desktop_save_export(
    app: AppHandle,
    window: WebviewWindow,
    state: tauri::State<'_, Desktop>,
    archive_id: String,
    job_id: String,
    manifest: Option<bool>,
) -> Result<Option<String>, String> {
    check_window(&window, &state, false)?;
    if !valid_id(&archive_id) || !valid_id(&job_id) {
        return Err("The export identity is invalid. Prepare a new export.".into());
    }
    let (url, token) = state.connection()?;
    tauri::async_runtime::spawn_blocking(move || {
        let manifest = manifest.unwrap_or(false);
        let dialog = app.dialog().file();
        let dialog = if manifest {
            dialog
                .set_title("Save processing manifest")
                .set_file_name("ias-export.analysis.json")
                .add_filter("JSON", &["json"])
        } else {
            dialog
                .set_title("Save full-resolution CSV")
                .set_file_name("ias-export.csv")
                .add_filter("CSV", &["csv"])
        };
        let Some(selected) = dialog.blocking_save_file() else {
            return Ok(None);
        };
        let destination = selected
            .into_path()
            .map_err(|_| "Choose a local file destination.")?;
        let parent = destination
            .parent()
            .ok_or("Choose a folder for the export file.")?;
        let resource = if manifest { "manifest" } else { "download" };
        let path = format!("/api/ias/archives/{archive_id}/exports/{job_id}/{resource}");
        let mut response = client(Duration::from_secs(3600))?
            .get(url.join(&path).map_err(|_| "Invalid export address")?)
            .bearer_auth(token)
            .send()
            .map_err(|_| "The export could not be downloaded. Prepare it again and retry.")?;
        if !response.status().is_success() {
            return Err(
                "The prepared export is unavailable or expired. Prepare a new export.".into(),
            );
        }
        let mut temporary = tempfile::NamedTempFile::new_in(parent)
            .map_err(|_| "The selected folder is not writable.")?;
        std::io::copy(&mut response, temporary.as_file_mut()).map_err(|_| {
            "The export could not be saved. Check available disk space and try again."
        })?;
        temporary
            .as_file_mut()
            .flush()
            .map_err(|_| "The export could not be finished.")?;
        temporary.persist(&destination).map_err(|_| {
            "The export could not replace the selected file. Check its permissions and try again."
        })?;
        Ok(Some(destination.display().to_string()))
    })
    .await
    .map_err(|_| "The export save operation could not finish.")?
}

fn begin_close(app: &AppHandle) {
    let state = app.state::<Desktop>().inner().clone();
    {
        let mut inner = state.lock();
        if inner.close_requested {
            return;
        }
        inner.close_requested = true;
    }
    let app = app.clone();
    thread::spawn(move || {
        let active = state
            .connection()
            .ok()
            .and_then(|(url, token)| {
                client(Duration::from_secs(5))
                    .ok()?
                    .get(url.join("/__desktop__/status").ok()?)
                    .bearer_auth(token)
                    .send()
                    .ok()?
                    .json::<Value>()
                    .ok()?
                    .get("active_imports")?
                    .as_u64()
            })
            .unwrap_or(0);
        if active > 0 {
            let quit = app.dialog().message("An import is still running. Explorer can finish the import before quitting, or stay open while you work.")
                .title("Import in progress").buttons(MessageDialogButtons::OkCancelCustom("Finish import and quit".into(), "Keep Explorer open".into())).blocking_show();
            if !quit {
                state.lock().close_requested = false;
                return;
            }
        }
        {
            let mut inner = state.lock();
            inner.phase = "closing".into();
            if inner.child.is_none() {
                drop(inner);
                app.exit(0);
                return;
            }
        }
        show_startup(&app);
        request_shutdown(&state);
    });
}

fn desktop_context() -> tauri::Context<tauri::Wry> {
    tauri::generate_context!()
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.unminimize();
                let _ = window.show();
                let _ = window.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![
            desktop_status,
            desktop_retry,
            desktop_choose_folder,
            desktop_save_export
        ])
        .setup(|app| {
            let directory = app.path().app_log_dir()?;
            fs::create_dir_all(&directory)?;
            let log_path = directory.join("desktop.log");
            if log_path
                .metadata()
                .map(|info| info.len() > 2_000_000)
                .unwrap_or(false)
            {
                let _ = fs::rename(&log_path, directory.join("desktop.previous.log"));
            }
            let state = Desktop(Arc::new(Mutex::new(Inner {
                phase: "starting".into(),
                error: None,
                log_path,
                url: None,
                token: String::new(),
                child: None,
                stdin: None,
                generation: 0,
                close_requested: false,
            })));
            app.manage(state.clone());
            let navigation_state = state.clone();
            WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("IAS Explorer")
                .inner_size(1280.0, 900.0)
                .min_inner_size(900.0, 650.0)
                .on_navigation(move |url| {
                    is_startup_url(url)
                        || navigation_state
                            .lock()
                            .url
                            .as_ref()
                            .is_some_and(|expected| is_backend_url(url, expected))
                })
                .build()?;
            let handle = app.handle().clone();
            thread::spawn(move || {
                if let Err(error) = start_backend(&handle) {
                    let generation = handle.state::<Desktop>().lock().generation;
                    fail(&handle, generation, error);
                }
            });
            Ok(())
        })
        .build(desktop_context())
        .expect("Could not initialize IAS Explorer desktop")
        .run(|app, event| match event {
            tauri::RunEvent::WindowEvent {
                label,
                event: tauri::WindowEvent::CloseRequested { api, .. },
                ..
            } if label == "main" => {
                api.prevent_close();
                begin_close(app);
            }
            tauri::RunEvent::ExitRequested { api, .. } => {
                let state = app.state::<Desktop>();
                let inner = state.lock();
                if inner.phase != "closing" || inner.child.is_some() {
                    drop(inner);
                    api.prevent_exit();
                    begin_close(app);
                }
            }
            _ => {}
        });
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn generated_acl_allows_only_the_intended_window_origins_and_commands() {
        let mut context = desktop_context();
        let authority = context.runtime_authority_mut();
        let workspace = tauri::ipc::Origin::Remote {
            url: Url::parse("http://127.0.0.1:45000/").unwrap(),
        };
        let external = tauri::ipc::Origin::Remote {
            url: Url::parse("https://example.org/").unwrap(),
        };
        for command in [
            "desktop_status",
            "desktop_retry",
            "desktop_choose_folder",
            "desktop_save_export",
        ] {
            assert!(
                authority
                    .resolve_access(command, "main", "main", &workspace)
                    .is_some(),
                "{command}"
            );
            assert!(authority
                .resolve_access(command, "main", "main", &external)
                .is_none());
            assert!(authority
                .resolve_access(command, "other", "other", &workspace)
                .is_none());
        }
        assert!(authority
            .resolve_access("desktop_status", "main", "main", &tauri::ipc::Origin::Local)
            .is_some());
        assert!(authority
            .resolve_access("desktop_retry", "main", "main", &tauri::ipc::Origin::Local)
            .is_some());
        assert!(authority
            .resolve_access(
                "desktop_choose_folder",
                "main",
                "main",
                &tauri::ipc::Origin::Local
            )
            .is_none());
        assert!(authority
            .resolve_access(
                "desktop_save_export",
                "main",
                "main",
                &tauri::ipc::Origin::Local
            )
            .is_none());
        assert!(authority
            .resolve_access("plugin:shell|execute", "main", "main", &workspace)
            .is_none());
    }
    #[test]
    fn startup_origin_does_not_accept_credentials_or_another_port() {
        let expected = startup_url();
        assert!(is_startup_url(&expected));
        let mut credentials = expected.clone();
        credentials.set_username("other").unwrap();
        assert!(!is_startup_url(&credentials));
        let mut other_port = expected;
        other_port.set_port(Some(45000)).unwrap();
        assert!(!is_startup_url(&other_port));
    }
    #[test]
    fn ready_address_is_exact_loopback_origin() {
        assert!(parse_ready_url("http://127.0.0.1:42001").is_ok());
        for value in [
            "http://localhost:42001",
            "http://127.0.0.1:42001/path",
            "https://127.0.0.1:42001",
            "http://user:pass@127.0.0.1:42001",
            "http://127.0.0.1:42001?token=leaked",
            "http://example.org:42001",
        ] {
            assert!(parse_ready_url(value).is_err(), "{value}");
        }
    }
    #[test]
    fn navigation_cannot_reach_another_local_service_or_external_host() {
        let expected = parse_ready_url("http://127.0.0.1:42001").unwrap();
        assert!(is_backend_url(
            &Url::parse("http://127.0.0.1:42001/ingestion").unwrap(),
            &expected
        ));
        assert!(!is_backend_url(
            &Url::parse("http://127.0.0.1:42002/").unwrap(),
            &expected
        ));
        assert!(!is_backend_url(
            &Url::parse("http://evil.example:42001/").unwrap(),
            &expected
        ));
    }
    #[test]
    fn download_identifiers_cannot_change_the_request_path() {
        assert!(valid_id("archive_123-abc"));
        for value in [
            "",
            "../secret",
            "id/download",
            "id?url=evil",
            "%2f",
            "\\windows",
        ] {
            assert!(!valid_id(value));
        }
    }
}
