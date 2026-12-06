fn main() {
    let runtime = std::path::Path::new("runtime/backend");
    let executable = if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        "tas-backend.exe"
    } else {
        "tas-backend"
    };
    if std::env::var("PROFILE").as_deref() == Ok("release") {
        assert!(
            runtime.join(executable).is_file(),
            "Run desktop:prepare before building a release; the frozen Python service is missing."
        );
    } else {
        // Checking Rust before freezing Python needs no placeholder executable.
        std::fs::create_dir_all(runtime)
            .expect("Could not create the ignored runtime staging folder");
    }
    let manifest = tauri_build::AppManifest::new().commands(&[
        "desktop_status",
        "desktop_retry",
        "desktop_choose_folder",
        "desktop_save_export",
    ]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(manifest))
        .expect("Could not build desktop command permissions");
}
