const webActions = {
  "settings-open": (element, event) => { openSettingsModal(); },
  "openScanModal": () => openScanModal(),
  "video-browse": (element, event) => { document.getElementById('video-file-input').click(); },
  "video-upload": (element, event) => { uploadTestVideos(element); },
  "scan-backdrop": (element, event) => { if (event.target === element) closeScanModal(); },
  "closeScanModal": () => closeScanModal(),
  "delete-backdrop": (element, event) => { if (event.target === element) closeDeleteModal(); },
  "delete-close": (element, event) => { closeDeleteModal(); },
  "delete-submit": (element, event) => { submitDeleteModal(); },
  "rename-backdrop": (element, event) => { if (event.target === element) closeRenameModal(); },
  "rename-close": (element, event) => { closeRenameModal(); },
  "rename-submit": (element, event) => { submitRenameModal(); },
  "settings-backdrop": (element, event) => { if (event.target === element) closeSettingsModal(); },
  "settings-close": (element, event) => { closeSettingsModal(); },
  "settings-ai": (element, event) => { switchSettingsTab('ai'); },
  "settings-alerts": (element, event) => { switchSettingsTab('alerts'); },
  "settings-quality": (element, event) => { switchSettingsTab('storage'); },
  "settings-links": (element, event) => { switchSettingsTab('links'); },
  "sms-contacts": () => {
    switchSettingsTab('alerts');
    document.querySelector('.settings-content').scrollTop = 0;
    $('emergency-contacts').focus({preventScroll:true});
  },
  "verify-update": (element, event) => { updateVerifyTime(element.value); },
  "verify-now": (element, event) => { setVerifyPreset(0); },
  "verify-fast": (element, event) => { setVerifyPreset(0.8); },
  "verify-default": (element, event) => { setVerifyPreset(1.5); },
  "verify-strict": (element, event) => { setVerifyPreset(2.5); },
  "contact-add": (element, event) => { addContact(); },
  "zalo-open": (element, event) => { openZaloLink(); },
  "quality-low": (element, event) => { chooseQuality('low'); },
  "quality-balanced": (element, event) => { chooseQuality('balanced'); },
  "quality-high": (element, event) => { chooseQuality('high'); },
  "settings-reset": (element, event) => { resetDefaultSettings(); },
  "settings-save": (element, event) => { saveSettingsUI(); },
  "zalo-backdrop": (element, event) => { if (event.target === element) closeZaloLink(); },
  "zalo-close": (element, event) => { closeZaloLink(); },
};
for (const type of ["click", "change", "input"]) {
  document.addEventListener(type, (event) => {
    const control = event.target.closest("[data-web-" + type + "]");
    const action = control?.getAttribute("data-web-" + type);
    if (action && Object.hasOwn(webActions, action)) webActions[action](control, event);
  });
}
document.addEventListener("click", (event) => {
  const control = event.target.closest("[data-edit-source], [data-delete-source]");
  if (!control) return;
  if (control.hasAttribute("data-edit-source")) openRenameModal(Number(control.dataset.editSource), event);
  else openDeleteModal(Number(control.dataset.deleteSource), event);
});
