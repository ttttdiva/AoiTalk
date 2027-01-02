"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { HelpPopover } from "@/components/ui/help-popover";

/** Right-hand panel on desktop; a full-screen non-modal sheet at 700px and below. */
export function AgentMapInspector({ kind, status, sheet = false, onClose, children }: { kind: string; status?: ReactNode; sheet?: boolean; onClose: () => void; children: ReactNode }) {
  const closeButton = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (sheet) closeButton.current?.focus(); }, [sheet]);
  return <aside
    className={`insp${sheet ? " sheet" : ""}`}
    role={sheet ? "dialog" : "complementary"}
    aria-modal={sheet ? false : undefined}
    aria-label={`${kind}の詳細`}
    tabIndex={-1}>
    <div className="insp-top"><span className="kind-lbl">{kind}</span>{status}<button ref={closeButton} type="button" className="icon-btn close" aria-label="パネルを閉じる" onClick={onClose}>✕</button></div>
    {children}
  </aside>;
}

/** Section heading inside the panel with an optional ？ for static explanations. */
export function PanelHeading({ children, help, label }: { children: ReactNode; help?: ReactNode; label?: string }) {
  return <h4>{children}{help && <HelpPopover label={label ?? (typeof children === "string" ? children : "説明")}>{help}</HelpPopover>}</h4>;
}
