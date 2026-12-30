fn main() {
    println!("cargo:rerun-if-changed=app.manifest");
    if std::env::var("PROFILE").as_deref() == Ok("release") {
        let mut res = winresource::WindowsResource::new();
        res.set_manifest_file("app.manifest");
        if let Err(err) = res.compile() {
            panic!("failed to embed Windows manifest: {err}");
        }
    }
}
