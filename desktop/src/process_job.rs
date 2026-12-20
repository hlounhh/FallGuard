#[cfg(windows)]
pub struct ChildJob(windows::Win32::Foundation::HANDLE);
#[cfg(windows)]
unsafe impl Send for ChildJob {}
#[cfg(windows)]
impl ChildJob {
    pub fn attach(raw: std::os::windows::io::RawHandle) -> Option<Self> {
        unsafe {
            use windows::{
                core::PCWSTR,
                Win32::{
                    Foundation::{CloseHandle, HANDLE},
                    System::JobObjects::*,
                },
            };
            let job = CreateJobObjectW(None, PCWSTR::null()).ok()?;
            let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            if SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                &limits as *const _ as *const _,
                std::mem::size_of_val(&limits) as u32,
            )
            .is_err()
                || AssignProcessToJobObject(job, HANDLE(raw)).is_err()
            {
                let _ = CloseHandle(job);
                return None;
            }
            Some(Self(job))
        }
    }
}
#[cfg(windows)]
impl Drop for ChildJob {
    fn drop(&mut self) {
        unsafe {
            let _ = windows::Win32::Foundation::CloseHandle(self.0);
        }
    }
}
