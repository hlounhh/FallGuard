use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Quality {
    Low,
    #[default]
    Balanced,
    High,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct StreamProfile {
    pub width: u32,
    pub fps: u32,
    pub jpeg: u32,
    pub substream: bool,
}

impl Quality {
    pub fn stream(self) -> StreamProfile {
        match self {
            Self::Low => StreamProfile { width: 480, fps: 30, jpeg: 55, substream: false },
            Self::Balanced => StreamProfile { width: 640, fps: 30, jpeg: 65, substream: false },
            Self::High => StreamProfile { width: 960, fps: 30, jpeg: 75, substream: false },
        }
    }
    pub fn preview(self, single: bool) -> crate::native::media::VideoProfile {
        let profile = self.stream();
        crate::native::media::VideoProfile {
            width: if single { profile.width } else { profile.width.min(512) },
            height: if single { profile.width * 9 / 16 } else { 288 },
            fps: profile.fps,
        }
    }
}

pub fn stream_url(url: &str, profile: StreamProfile) -> String {
    let Ok(mut parsed) = reqwest::Url::parse(url) else { return url.to_owned() };
    if parsed.scheme() == "rtsp" && parsed.path() == "/cam/realmonitor" {
        let pairs: Vec<(String, String)> = parsed.query_pairs()
            .filter(|(key, _)| key != "subtype")
            .map(|(key, value)| (key.into_owned(), value.into_owned())).collect();
        parsed.query_pairs_mut().clear().extend_pairs(pairs)
            .append_pair("subtype", if profile.substream { "1" } else { "0" });
    }
    parsed.to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn every_display_level_keeps_full_rate_main_stream_without_losing_credentials_or_channel() {
        let input = "rtsp://admin:p%40ss@127.0.0.1:18554/cam/realmonitor?channel=1&subtype=0";
        let low = reqwest::Url::parse(&stream_url(input, Quality::Low.stream())).unwrap();
        assert_eq!(low.password(), Some("p%40ss"));
        assert_eq!(low.port(), Some(18554));
        assert_eq!(low.query().unwrap(), "channel=1&subtype=0");
        assert!(stream_url(low.as_str(), Quality::High.stream()).contains("subtype=0"));
        assert_eq!(stream_url("rtsp://host/Streaming/Channels/101", Quality::Low.stream()),
                   "rtsp://host/Streaming/Channels/101");
    }
}
