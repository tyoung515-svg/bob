//! Claim the portal data directory before creating any WebView. The kernel
//! owns the claim and queues a wake even while the first window is starting.
use std::{io, path::Path};
use tauri::Manager;

#[cfg(target_os = "linux")]
pub struct Instance(std::os::unix::net::UnixDatagram);

#[cfg(target_os = "linux")]
impl Instance {
    pub fn acquire(root: &Path) -> io::Result<Option<Self>> {
        use std::os::linux::net::SocketAddrExt;
        use std::os::unix::{
            fs::{DirBuilderExt, MetadataExt},
            net::{SocketAddr, UnixDatagram},
        };
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(root)?;
        let dir = root.metadata()?;
        let name = format!(
            "bob-portal-{}-{}-{}",
            unsafe { libc::geteuid() },
            dir.dev(),
            dir.ino()
        );
        let addr = SocketAddr::from_abstract_name(name)?;
        loop {
            match UnixDatagram::bind_addr(&addr) {
                Ok(socket) => return Ok(Some(Self(socket))),
                Err(e) if e.kind() == io::ErrorKind::AddrInUse => {
                    let sender = UnixDatagram::unbound()?;
                    sender.set_nonblocking(true)?;
                    match sender.send_to_addr(b"show", &addr) {
                        // The other program ended just now: this one takes its place.
                        Err(e) if e.kind() == io::ErrorKind::ConnectionRefused => continue,
                        // A full queue means there's already a wake pending.
                        Err(e) if e.kind() != io::ErrorKind::WouldBlock => return Err(e),
                        _ => return Ok(None),
                    }
                }
                Err(e) => return Err(e),
            }
        }
    }

    fn wait(&self) -> bool {
        self.0.recv(&mut [0; 4]).is_ok()
    }
}

#[cfg(windows)]
pub struct Instance(std::os::windows::io::OwnedHandle);

#[cfg(windows)]
impl Instance {
    pub fn acquire(root: &Path) -> io::Result<Option<Self>> {
        use std::os::windows::io::{FromRawHandle, OwnedHandle};
        use windows_sys::Win32::Foundation::{GetLastError, SetLastError, ERROR_ALREADY_EXISTS};
        use windows_sys::Win32::System::Threading::{CreateEventW, SetEvent};
        std::fs::create_dir_all(root)?;
        let name: Vec<_> = crate::windows::instance_guard_name(&root.canonicalize()?)
            .encode_utf16()
            .chain(Some(0))
            .collect();
        // A named auto-reset event is both the claim and the wake signal.
        unsafe {
            SetLastError(0);
            let handle = CreateEventW(std::ptr::null(), 0, 0, name.as_ptr());
            if handle.is_null() {
                return Err(io::Error::last_os_error());
            }
            let exists = GetLastError() == ERROR_ALREADY_EXISTS;
            let owned = OwnedHandle::from_raw_handle(handle);
            if exists {
                if SetEvent(handle) == 0 {
                    return Err(io::Error::last_os_error());
                }
                return Ok(None);
            }
            Ok(Some(Self(owned)))
        }
    }

    fn wait(&self) -> bool {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::System::Threading::{WaitForSingleObject, INFINITE};
        unsafe { WaitForSingleObject(self.0.as_raw_handle(), INFINITE) == 0 }
    }
}

impl Instance {
    pub fn listen(self, app: tauri::AppHandle) {
        std::thread::spawn(move || {
            while self.wait() {
                let Some(window) = app.get_webview_window("main") else {
                    break;
                };
                let _ = window.show();
                let _ = window.unminimize();
                // GTK updates the minimized flag asynchronously. Wait off the UI thread.
                for _ in 0..20 {
                    if !window.is_minimized().unwrap_or(false) {
                        break;
                    }
                    std::thread::sleep(std::time::Duration::from_millis(25));
                }
                let _ = window.set_focus();
            }
        });
    }
}

#[test]
fn one_instance_per_data_folder_with_wake_and_release() {
    let root = std::env::temp_dir().join(format!("bob-instance-{}", uuid::Uuid::new_v4()));
    let first = Instance::acquire(&root).unwrap().unwrap();
    assert!(Instance::acquire(&root.join(".")).unwrap().is_none());
    assert!(first.wait());
    let other = Instance::acquire(&root.join("other")).unwrap().unwrap();
    drop(first);
    assert!(Instance::acquire(&root).unwrap().is_some());
    drop(other);
    std::fs::remove_dir_all(root).unwrap();
}
