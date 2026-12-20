use std::{env, path::PathBuf, process::Command};

fn main() {
    println!("cargo:rerun-if-changed=assets/fallguard.rc");
    println!("cargo:rerun-if-changed=assets/fallguard.ico");
    println!("cargo:rerun-if-env-changed=RC");
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let output = PathBuf::from(env::var_os("OUT_DIR").expect("Cargo output directory"));
    let gnu = env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("gnu");
    let compiler =
        env::var_os("RC").unwrap_or_else(|| if gnu { "windres" } else { "rc.exe" }.into());
    let resource = output.join(if gnu {
        "fallguard-icon.o"
    } else {
        "fallguard-icon.res"
    });
    let mut command = Command::new(compiler);
    if gnu {
        command
            .args(["-i", "assets/fallguard.rc", "-O", "coff", "-o"])
            .arg(&resource);
    } else {
        command
            .args(["/nologo", "/fo"])
            .arg(&resource)
            .arg("assets/fallguard.rc");
    }
    let status = command
        .status()
        .expect("Install the Windows resource compiler (windres or rc.exe), or set RC");
    assert!(status.success(), "Windows icon resource compilation failed");
    println!(
        "cargo:rustc-link-arg-bin=fallguard-desktop={}",
        resource.display()
    );
}
