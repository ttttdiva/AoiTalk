//! Companion front model files, served from the selected release only.
//! Explicit list: no other /front/ or /front3d/ path is ever served.

pub(super) const FILES: [&str; 21] = [
    "/front/index.html",
    "/front/home.js",
    "/front/reaction.js",
    "/front/voice.js",
    "/front3d/index.html",
    "/front3d/home.js",
    "/front3d/engine.js",
    "/front3d/model.js",
    "/front3d112/index.html",
    "/front3d112/home.js",
    "/front3d112/engine.js",
    "/front3d112/model.js",
    "/front3d113/index.html",
    "/front3d113/home.js",
    "/front3d113/engine.js",
    "/front3d113/model.js",
    "/front3d113/model2.js",
    "/front3db/index.html",
    "/front3db/home.js",
    "/front3db/engine.js",
    "/front3db/model.js",
];

/// The 3D model may not be handed to strangers, so its page is only for a
/// signed-in user. The app asks for the same files below `/api/`.
pub(super) fn member_file(path: &str) -> Option<&'static str> {
    let path = path.strip_prefix("/api/companion").unwrap_or(path);
    FILES.into_iter().find(|file| {
        *file == path
            && (file.starts_with("/front3d/")
                || file.starts_with("/front3d112/")
                || file.starts_with("/front3d113/")
                || file.starts_with("/front3db/"))
    })
}

#[cfg(test)]
mod tests {
    use super::super::web_catalog::{extra_file, member_file};

    #[test]
    fn only_listed_front_files_are_served() {
        for path in [
            "/front/index.html",
            "/front/home.js",
            "/front/reaction.js",
            "/front/voice.js",
            "/front3d/index.html",
            "/front3d/home.js",
            "/front3d/engine.js",
            "/front3d/model.js",
            "/front3d112/index.html",
            "/front3d112/home.js",
            "/front3d112/engine.js",
            "/front3d112/model.js",
            "/front3d113/index.html",
            "/front3d113/home.js",
            "/front3d113/engine.js",
            "/front3d113/model.js",
            "/front3d113/model2.js",
            "/front3db/index.html",
            "/front3db/home.js",
            "/front3db/engine.js",
            "/front3db/model.js",
        ] {
            assert!(extra_file(path), "{path}");
        }
        for path in [
            "/front",
            "/front/",
            "/front/other.js",
            "/front3d/",
            "/front3d/voice.js",
            "/front3d112/voice.js",
            "/front3d113/voice.js",
            "/front3db/voice.js",
            "/front/../index.html",
        ] {
            assert!(!extra_file(path), "{path}");
        }
    }

    #[test]
    fn the_app_reads_only_the_3d_page_below_the_api() {
        assert_eq!(member_file("/front3d/model.js"), Some("/front3d/model.js"));
        assert_eq!(
            member_file("/api/companion/front3d112/model.js"),
            Some("/front3d112/model.js")
        );
        assert_eq!(
            member_file("/api/companion/front3d/model.js"),
            Some("/front3d/model.js")
        );
        assert_eq!(
            member_file("/api/companion/front3d113/model2.js"),
            Some("/front3d113/model2.js")
        );
        assert_eq!(
            member_file("/api/companion/front3db/model.js"),
            Some("/front3db/model.js")
        );
        for path in [
            "/front/home.js",
            "/api/companion/front/home.js",
            "/api/companion/front3d/other.js",
            "/api/companion/front3d112/other.js",
            "/api/companion/front3d113/other.js",
            "/api/companion/front3db/other.js",
            "/api/companion/front3d/",
        ] {
            assert_eq!(member_file(path), None, "{path}");
        }
    }
}
