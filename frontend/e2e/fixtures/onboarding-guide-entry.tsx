import React, { useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { UserSettingsProvider } from "@/contexts/user-settings-context";
import { OnboardingGuideOverlay } from "@/components/onboarding/onboarding-guide-overlay";
import { WEB_ONBOARDING_GUIDE_STEPS } from "@/lib/onboarding-guide/steps";

type AuthSession = {
  authenticated: boolean;
  user: {
    id: string;
    username: string;
    password_reset_required: boolean;
  } | null;
};

function FixtureApp() {
  const [session, setSession] = useState<AuthSession | null>(null);
  const [workspace, setWorkspace] = useState("チャット");
  const [commandPaletteOpen, setCommandPaletteOpen] = useState(false);
  const [aoiDotsOpen, setAoiDotsOpen] = useState(false);
  const [userMenuOpen, setUserMenuOpen] = useState(false);

  const loadSession = useCallback(async () => {
    const res = await fetch("/api/auth/status", {
      credentials: "include",
      cache: "no-store",
    });
    const data = (await res.json()) as AuthSession;
    setSession(data);
  }, []);

  useEffect(() => {
    let cancelled = false;
    void fetch("/api/auth/status", {
      credentials: "include",
      cache: "no-store",
    })
      .then((res) => res.json() as Promise<AuthSession>)
      .then((data) => {
        if (!cancelled) setSession(data);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && commandPaletteOpen) {
        event.preventDefault();
        setCommandPaletteOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [commandPaletteOpen]);

  const handleLogout = async () => {
    await fetch("/api/auth/logout", {
      method: "POST",
      credentials: "include",
    });
    setUserMenuOpen(false);
    setCommandPaletteOpen(false);
    setAoiDotsOpen(false);
    await loadSession();
  };

  if (!session) {
    return <div data-testid="fixture-loading">読み込み中...</div>;
  }

  if (!session.authenticated || !session.user) {
    return (
      <main data-testid="fixture-login-screen" style={{ padding: 24 }}>
        <h1>ログイン画面</h1>
        <p data-testid="fixture-auth-state">logged-out</p>
      </main>
    );
  }

  const user = session.user;

  return (
    <UserSettingsProvider key={user.id} userId={user.id}>
      <div
        data-shell="contextual-workspace"
        data-testid="fixture-shell"
        data-active-user={user.id}
        style={{
          display: "flex",
          width: "100vw",
          height: "100vh",
          overflow: "hidden",
          background: "#0f172a",
          color: "#f8fafc",
          fontFamily: "system-ui, sans-serif",
        }}
      >
        <aside
          data-shell-region="global-rail"
          style={{
            width: 56,
            flexShrink: 0,
            display: "flex",
            flexDirection: "column",
            borderRight: "1px solid #334155",
            background: "#111827",
            padding: "8px 6px",
            gap: 8,
          }}
        >
          <nav
            aria-label="Workspace"
            style={{
              display: "flex",
              flexDirection: "column",
              gap: 8,
              padding: "4px 0",
            }}
          >
            {["チャット", "タスク", "Docs"].map((tab) => (
              <button
                key={tab}
                type="button"
                aria-label={tab}
                aria-current={workspace === tab ? "page" : undefined}
                onClick={() => setWorkspace(tab)}
                style={{
                  height: 36,
                  borderRadius: 6,
                  border: "1px solid #334155",
                  background: workspace === tab ? "#2563eb" : "#1e293b",
                  color: "#f8fafc",
                  fontSize: 11,
                  cursor: "pointer",
                }}
              >
                {tab}
              </button>
            ))}
          </nav>
        </aside>

        <div
          style={{
            display: "flex",
            flexDirection: "column",
            flex: 1,
            minWidth: 0,
          }}
        >
          <header
            data-shell-region="global-context"
            style={{
              height: 56,
              flexShrink: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              padding: "0 12px",
              borderBottom: "1px solid #334155",
              background: "#1e293b",
            }}
          >
            <div data-testid="active-workspace" style={{ fontSize: 13 }}>
              AoiTalk / {workspace}
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <button
                type="button"
                aria-label="検索・コマンドパレットを開く"
                onClick={() => setCommandPaletteOpen(true)}
                style={{
                  height: 32,
                  padding: "0 10px",
                  borderRadius: 6,
                  border: "1px solid #475569",
                  background: "#0f172a",
                  color: "#cbd5e1",
                  fontSize: 12,
                  cursor: "pointer",
                }}
              >
                検索
              </button>

              <button
                type="button"
                data-testid="aoidots-toggle"
                data-aoidots-open={aoiDotsOpen ? "true" : "false"}
                aria-label={aoiDotsOpen ? "AoiDotsを閉じる" : "AoiDotsを開く"}
                aria-pressed={aoiDotsOpen}
                onClick={() => setAoiDotsOpen((open) => !open)}
                style={{
                  width: 32,
                  height: 32,
                  borderRadius: 6,
                  border: "1px solid #475569",
                  background: aoiDotsOpen ? "#2563eb" : "#0f172a",
                  color: "#f8fafc",
                  cursor: "pointer",
                }}
              >
                D
              </button>

              <div style={{ position: "relative" }}>
                <button
                  type="button"
                  aria-label="ユーザーメニューを開く"
                  onClick={() => setUserMenuOpen((open) => !open)}
                  style={{
                    width: 32,
                    height: 32,
                    borderRadius: "9999px",
                    border: "1px solid #475569",
                    background: "#334155",
                    color: "#f8fafc",
                    cursor: "pointer",
                  }}
                >
                  {user.username.slice(0, 1).toUpperCase()}
                </button>
                {userMenuOpen && (
                  <div
                    role="menu"
                    data-testid="user-menu-dropdown"
                    style={{
                      position: "absolute",
                      right: 0,
                      top: 40,
                      zIndex: 50,
                      minWidth: 140,
                      padding: 6,
                      borderRadius: 8,
                      border: "1px solid #475569",
                      background: "#1e293b",
                    }}
                  >
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => void handleLogout()}
                      style={{
                        width: "100%",
                        padding: "6px 8px",
                        textAlign: "left",
                        background: "transparent",
                        color: "#f8fafc",
                        border: 0,
                        cursor: "pointer",
                      }}
                    >
                      ログアウト
                    </button>
                  </div>
                )}
              </div>
            </div>
          </header>

          <main style={{ flex: 1, padding: 16 }}>
            <p data-testid="active-user-label">ログイン中: {user.username}</p>
            {user.password_reset_required && (
              <p data-testid="password-reset-banner">初期パスワード変更必須</p>
            )}
            {aoiDotsOpen && (
              <aside
                data-testid="aoidots-panel"
                style={{
                  marginTop: 12,
                  padding: 12,
                  borderRadius: 8,
                  border: "1px solid #334155",
                  background: "#1e293b",
                }}
              >
                AoiDots パネル表示中
              </aside>
            )}
          </main>
        </div>

        {commandPaletteOpen && (
          <div
            role="dialog"
            aria-label="コマンドパレット"
            data-testid="command-palette-dialog"
            style={{
              position: "fixed",
              top: 80,
              left: "50%",
              transform: "translateX(-50%)",
              zIndex: 50,
              width: 320,
              padding: 16,
              borderRadius: 10,
              border: "1px solid #475569",
              background: "#1e293b",
              color: "#f8fafc",
            }}
          >
            <p>コマンドパレット</p>
            <button
              type="button"
              onClick={() => setCommandPaletteOpen(false)}
            >
              パレットを閉じる
            </button>
          </div>
        )}

        <OnboardingGuideOverlay
          userId={user.id}
          passwordResetRequired={user.password_reset_required}
          steps={WEB_ONBOARDING_GUIDE_STEPS}
        />
      </div>
    </UserSettingsProvider>
  );
}

const mount = document.getElementById("root");
if (mount) {
  createRoot(mount).render(<FixtureApp />);
}
