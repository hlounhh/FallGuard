use serde::{Deserialize, Serialize};
#[derive(Clone, Default, Serialize, Deserialize, PartialEq, Debug)]
pub struct Contact {
    pub name: String,
    pub phone: String,
}
#[derive(Clone, Default, Serialize, Deserialize, PartialEq)]
#[serde(default)]
pub struct Alerts {
    pub contacts: Vec<Contact>,
}
#[derive(Clone, Serialize, Deserialize, PartialEq, Debug)]
#[serde(default)]
pub struct Storage {
    pub record: bool,
    pub pre_seconds: u32,
    pub post_seconds: u32,
    pub snapshot: bool,
    pub cleanup_days: u32,
}
impl Default for Storage {
    fn default() -> Self {
        Self {
            record: true,
            pre_seconds: 5,
            post_seconds: 10,
            snapshot: true,
            cleanup_days: 14,
        }
    }
}
#[derive(Clone, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct LocalSettings {
    pub quality: crate::quality::Quality,
    pub alerts: Alerts,
    pub storage: Storage,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub notifications: Option<Notifications>,
}
#[derive(Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Notifications {
    pub sound: bool,
    pub notices: bool,
}
impl Default for Notifications {
    fn default() -> Self {
        Self {
            sound: true,
            notices: true,
        }
    }
}
impl LocalSettings {
    pub fn load(root: &std::path::Path) -> Option<Self> {
        serde_json::from_slice(&std::fs::read(root.join("data/logs/native-ui-settings.json")).ok()?)
            .ok()
    }
    pub fn save(&self, root: &std::path::Path) -> Result<(), String> {
        let bytes =
            serde_json::to_vec_pretty(self).map_err(|_| "Không mã hóa được cấu hình riêng tư.")?;
        let path = root.join("data/logs/native-ui-settings.json");
        let temporary = path.with_extension(format!("{}.tmp", uuid::Uuid::new_v4()));
        use std::io::Write;
        let mut file =
            std::fs::File::create(&temporary).map_err(|_| "Không mở được file cài đặt.")?;
        file.write_all(&bytes)
            .and_then(|_| file.sync_all())
            .map_err(|_| "Không lưu được cài đặt.")?;
        std::fs::rename(&temporary, &path).map_err(|_| "Không ghi được cài đặt.")?;
        Ok(())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn retired_notification_fields_do_not_block_loading_or_save() {
        let legacy = serde_json::json!({"telegram_enabled":true,"telegram_token":"dpapi:unreadable-old-token","chat_id":"old-id","webhook_enabled":true,"webhook_url":"invalid-retired-url","contacts":[{"name":"Nguoi nha","phone":"0900000000"}]});
        let settings: Alerts = serde_json::from_value(legacy).unwrap();
        assert_eq!(settings.contacts[0].name, "Nguoi nha");
        let saved = serde_json::to_value(settings).unwrap();
        assert!(saved.get("telegram_enabled").is_none());
        assert!(saved.get("telegram_token").is_none());
        assert!(saved.get("chat_id").is_none());
        assert!(saved.get("webhook_enabled").is_none());
        assert!(saved.get("webhook_url").is_none());
    }
    #[test]
    fn web_and_native_share_notifications_without_overriding_legacy_preferences() {
        let legacy: LocalSettings =
            serde_json::from_value(serde_json::json!({"alerts":{},"storage":{}})).unwrap();
        assert!(legacy.notifications.is_none());
        assert_eq!(legacy.quality, crate::quality::Quality::Balanced);
        let root = std::env::temp_dir().join(format!("fg-shared-prefs-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(root.join("data/logs")).unwrap();
        let mut settings = LocalSettings::default();
        settings.quality = crate::quality::Quality::High;
        settings.notifications = Some(Notifications {
            sound: false,
            notices: true,
        });
        settings.alerts.contacts.push(Contact {
            name: "Fixture contact".into(),
            phone: "0123456789".into(),
        });
        settings.save(&root).unwrap();
        settings.storage.pre_seconds = 10;
        settings.save(&root).unwrap();
        let loaded = LocalSettings::load(&root).unwrap();
        assert_eq!(loaded.quality, crate::quality::Quality::High);
        assert!(!loaded.notifications.unwrap().sound);
        assert_eq!(loaded.storage.pre_seconds, 10);
        assert_eq!(loaded.alerts.contacts, settings.alerts.contacts);
        std::fs::remove_file(root.join("data/logs/native-ui-settings.json")).unwrap();
        std::fs::remove_dir(root.join("data/logs")).unwrap();
        std::fs::remove_dir(root.join("data")).unwrap();
        std::fs::remove_dir(root).unwrap();
    }
}
