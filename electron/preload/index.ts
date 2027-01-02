// Restricted preload: exposes a typed, allowlisted API. No Node, no generic invoke, no backend token.
import { contextBridge, ipcRenderer, type IpcRendererEvent } from "electron";
import { IPC, type MainPush, type VinxaBridge } from "../shared/contract";

const call = (channel: string, ...args: unknown[]) => ipcRenderer.invoke(channel, ...args);

const bridge: VinxaBridge = {
  getAppStatus: () => call(IPC.getAppStatus),
  getReadiness: () => call(IPC.getReadiness),
  listDevices: () => call(IPC.listDevices),
  getSettings: () => call(IPC.getSettings),
  updateSettings: (patch) => call(IPC.updateSettings, patch),
  getSnapshot: () => call(IPC.getSnapshot),
  confirmConsentAndStart: (req) => call(IPC.confirmConsentAndStart, req),
  pause: () => call(IPC.pause),
  resume: () => call(IPC.resume),
  stop: () => call(IPC.stop),
  acknowledgeError: () => call(IPC.acknowledgeError),
  listSessions: (q, offset) => call(IPC.listSessions, q, offset),
  getSession: (id) => call(IPC.getSession, id),
  listSegments: (id) => call(IPC.listSegments, id),
  renameSession: (id, title) => call(IPC.renameSession, id, title),
  retryNotes: (id) => call(IPC.retryNotes, id),
  exportMarkdown: (id) => call(IPC.exportMarkdown, id),
  deleteSession: (id) => call(IPC.deleteSession, id),
  showCaptions: () => call(IPC.showCaptions),
  hideCaptions: () => call(IPC.hideCaptions),
  showDashboard: () => call(IPC.showDashboard),
  getOverlayPrefs: () => call(IPC.getOverlayPrefs),
  setOverlayPrefs: (prefs) => call(IPC.setOverlayPrefs, prefs),
  resetOverlayPosition: () => call(IPC.resetOverlayPosition),
  openDataFolder: () => call(IPC.openDataFolder),
  restartAudio: (req) => call(IPC.restartAudio, req),
  closeConsent: () => call(IPC.closeConsent),
  minimizeConsent: () => call(IPC.minimizeConsent),
  consentPainted: (openId) => call(IPC.consentPainted, openId),
  getCachedDevices: () => call(IPC.getCachedDevices),
  setOverlayCollapsed: (collapsed) => call(IPC.setOverlayCollapsed, collapsed),
  setConsentTall: (tall) => call(IPC.setConsentTall, tall),
  getSpeakerInfo: () => call(IPC.getSpeakerInfo),
  downloadSpeakerModel: (expectedBytes) => call(IPC.downloadSpeakerModel, expectedBytes),
  cancelSpeakerModelDownload: () => call(IPC.cancelSpeakerModelDownload),
  removeSpeakerModel: () => call(IPC.removeSpeakerModel),
  listSessionSpeakers: (id) => call(IPC.listSessionSpeakers, id),
  renameSpeaker: (id, key, name) => call(IPC.renameSpeaker, id, key, name),
  mergeSpeakers: (id, source, target) => call(IPC.mergeSpeakers, id, source, target),
  reassignSegment: (id, segmentId, key) => call(IPC.reassignSegment, id, segmentId, key),
  undoSpeakerEdit: (id) => call(IPC.undoSpeakerEdit, id),
  getOfflineInfo: () => call(IPC.getOfflineInfo),
  listMeetingWindows: () => call(IPC.listMeetingWindows),
  getNamesStatus: () => call(IPC.getNamesStatus),
  stopNames: () => call(IPC.stopNames),
  revokeNames: () => call(IPC.revokeNames),
  getModeRecommendation: () => call(IPC.getModeRecommendation),
  downloadOfflineModel: (bytes) => call(IPC.downloadOfflineModel, bytes),
  cancelOfflineModelDownload: () => call(IPC.cancelOfflineModelDownload),
  importOfflineModel: () => call(IPC.importOfflineModel),
  removeOfflineModel: () => call(IPC.removeOfflineModel),
  listSpeakerSuggestions: (id) => call(IPC.listSpeakerSuggestions, id),
  acceptSpeakerSuggestion: (id, segmentId, name, expected, revision) => call(IPC.acceptSpeakerSuggestion, id, segmentId, name, expected, revision),
  dismissSpeakerSuggestion: (id, segmentId, expected, revision) => call(IPC.dismissSpeakerSuggestion, id, segmentId, expected, revision),
  regenerateNotes: (id) => call(IPC.regenerateNotes, id),
  onPush: (listener) => {
    const handler = (_e: IpcRendererEvent, msg: MainPush) => listener(msg);
    ipcRenderer.on(IPC.push, handler);
    return () => ipcRenderer.removeListener(IPC.push, handler);
  },
};

contextBridge.exposeInMainWorld("vinxa", bridge);
