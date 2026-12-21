import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Shell } from "./app/Shell";
import { getBridge } from "./lib/bridge";
import { ConsentPopup } from "./overlay/ConsentPopup";
import { Overlay, RecordingBadge } from "./overlay/Overlay";
import { LiveProvider } from "./state/LiveProvider";
import "./styles.css";

const view = new URLSearchParams(window.location.search).get("view") ?? "main";
document.documentElement.dataset.view = view;
if (view === "overlay" || view === "badge") document.body.style.background = "transparent";

function Root() {
  if (!getBridge()) {
    return (
      <div className="flex h-full items-center justify-center p-8 text-center text-[13px] text-muted">
        Vinxa runs as a desktop app. Start it with <code className="mx-1 font-mono">npm run dev</code>.
      </div>
    );
  }
  return (
    <LiveProvider>
      {view === "overlay" ? <Overlay /> : view === "badge" ? <RecordingBadge /> : view === "consent" ? <ConsentPopup /> : <Shell />}
    </LiveProvider>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
