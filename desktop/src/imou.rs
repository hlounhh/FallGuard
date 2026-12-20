pub mod qr;
pub mod routes;

#[cfg(windows)]
pub(crate) fn vault(bytes: &[u8], decrypt: bool) -> Result<Vec<u8>, String> {
    unsafe {
        use windows::{
            core::PCWSTR,
            Win32::{
                Foundation::{LocalFree, HLOCAL},
                Security::Cryptography::*,
            },
        };
        let input = CRYPT_INTEGER_BLOB {
            cbData: bytes.len() as u32,
            pbData: bytes.as_ptr() as *mut u8,
        };
        let mut output = CRYPT_INTEGER_BLOB::default();
        let result = if decrypt {
            CryptUnprotectData(
                &input,
                None,
                None,
                None,
                None,
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut output,
            )
        } else {
            CryptProtectData(
                &input,
                PCWSTR::null(),
                None,
                None,
                None,
                CRYPTPROTECT_UI_FORBIDDEN,
                &mut output,
            )
        };
        result.map_err(|_| "Windows không bảo vệ/đọc được phiên Imou.".to_string())?;
        let value = std::slice::from_raw_parts(output.pbData, output.cbData as usize).to_vec();
        let _ = LocalFree(Some(HLOCAL(output.pbData as *mut _)));
        Ok(value)
    }
}
#[cfg(not(windows))]
pub(crate) fn vault(_: &[u8], _: bool) -> Result<Vec<u8>, String> {
    Err("Cần kho khóa Windows cho phiên Imou.".into())
}
