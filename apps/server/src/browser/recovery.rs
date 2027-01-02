//! Admission only. Neither lock is an exit receipt for a previous worker.
use std::{fs::File, io, path::Path};

pub struct ProfileBarrier {
    _locks: [File; 2],
}

impl ProfileBarrier {
    #[cfg(not(windows))]
    pub(crate) fn lock_pair(_: &Path, _: &str) -> io::Result<Self> {
        Err(io::ErrorKind::Unsupported.into())
    }

    #[cfg(windows)]
    pub(crate) fn lock_pair(data: &Path, owner: &str) -> io::Result<Self> {
        use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
        let root = data.canonicalize()?;
        let lock = |mode: &str| -> io::Result<File> {
            let mut path = root.clone();
            for part in ["browser-profiles", "managed", mode, owner, ".aoitalk.lock"] {
                path.push(part);
                let meta = path.symlink_metadata()?;
                if meta.file_attributes() & 0x400 != 0 || path.canonicalize()? != path {
                    return Err(io::ErrorKind::InvalidData.into());
                }
            }
            // Existing files only. Exclude open handles and replacement as well
            // as conflicting byte-range locks from ManagedBrowser::lease.
            let file = File::options().write(true).share_mode(0).open(path)?;
            if !file.metadata()?.is_file() {
                return Err(io::ErrorKind::InvalidData.into());
            }
            file.try_lock().map_err(io::Error::from)?;
            Ok(file)
        };
        Ok(Self {
            _locks: [lock("interactive")?, lock("automation")?],
        })
    }
}

#[cfg(all(test, windows))]
#[test]
fn both_existing_locks_are_required_and_held() {
    use std::fs;
    let root = std::env::temp_dir().join(format!("profile-lock-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let paths = ["interactive", "automation"].map(|mode| {
        let dir = root
            .join("browser-profiles/managed")
            .join(mode)
            .join("fixture");
        fs::create_dir_all(&dir).unwrap();
        dir.join(".aoitalk.lock")
    });
    let acquire = || ProfileBarrier::lock_pair(&root, "fixture");
    File::create_new(&paths[0]).unwrap();
    assert!(acquire().is_err());
    assert!(!paths[1].exists());
    File::create_new(&paths[1]).unwrap();
    for path in &paths {
        let busy = File::options().write(true).open(path).unwrap();
        busy.try_lock().unwrap();
        assert!(acquire().is_err());
    }
    let pair = acquire().unwrap();
    for path in &paths {
        assert!(File::options().write(true).open(path).is_err());
    }
    drop(pair);
    drop(acquire().unwrap());
    fs::remove_dir_all(root).unwrap();
}
