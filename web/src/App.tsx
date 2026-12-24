import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { BrowserRouter, Navigate, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { api, ApiError, type Profile } from "./api";
import AuthPage from "./pages/AuthPage";
import ChatPage from "./pages/ChatPage";
import GroupPage, { JoinGroup } from "./pages/GroupPage";
import OrdersPage from "./pages/OrdersPage";
import ProfilePage from "./pages/ProfilePage";
import TokensPage from "./pages/TokensPage";

interface Session {
  profile: Profile;
  setProfile: (p: Profile) => void;
  logout: () => Promise<void>;
}

const SessionContext = createContext<Session | null>(null);

export function useSession(): Session {
  const s = useContext(SessionContext);
  if (!s) throw new Error("useSession outside a signed-in page");
  return s;
}

export default function App() {
  const [profile, setProfile] = useState<Profile | null | undefined>(undefined);

  useEffect(() => {
    api<Profile>("/api/profile")
      .then(setProfile)
      .catch((e) => {
        if (e instanceof ApiError && e.status === 401) setProfile(null);
        else throw e;
      });
  }, []);

  const logout = useCallback(async () => {
    await api("/api/auth/logout", { method: "POST" });
    setProfile(null);
  }, []);

  if (profile === undefined) return <div className="boot">Loading…</div>;

  return (
    <BrowserRouter>
      {profile === null ? (
        <Routes>
          <Route path="/login" element={<AuthPage mode="login" onAuthed={setProfile} />} />
          <Route path="/signup" element={<AuthPage mode="signup" onAuthed={setProfile} />} />
          <Route path="*" element={<ToLogin />} />
        </Routes>
      ) : (
        <SessionContext.Provider value={{ profile, setProfile, logout }}>
          <Shell>
            <Routes>
              <Route path="/" element={<ChatPage />} />
              <Route path="/orders" element={<OrdersPage />} />
              <Route path="/orders/:orderId" element={<OrdersPage />} />
              <Route path="/profile" element={<ProfilePage />} />
              <Route path="/tokens" element={<TokensPage />} />
              <Route path="/group/:token" element={<JoinGroup />} />
              <Route path="/groups/:groupId" element={<GroupPage />} />
              {/* just signed in: back to an invite link if that's where they came from */}
              <Route path="/signup" element={<Navigate to={nextPath() ?? "/profile?welcome=1"} replace />} />
              <Route path="/login" element={<Navigate to={nextPath() ?? "/"} replace />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Shell>
        </SessionContext.Provider>
      )}
    </BrowserRouter>
  );
}

/** Signed out on an invite link: log in or sign up first, then come back to it. */
function ToLogin() {
  const { pathname } = useLocation();
  const next = pathname.startsWith("/group/") ? `?next=${encodeURIComponent(pathname)}` : "";
  return <Navigate to={`/login${next}`} replace />;
}

/** Where to go after signing in: only an invite path of this app, never another site. */
export function nextPath(search: string = window.location.search): string | null {
  const next = new URLSearchParams(search).get("next");
  return next && /^\/group\/[\w.-]+$/.test(next) ? next : null;
}

function Shell({ children }: { children: React.ReactNode }) {
  const { profile, logout } = useSession();
  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <span className="logo">🧞</span> Twiggy <span className="brand-sub">Genie</span>
        </div>
        <nav>
          <NavLink to="/" end>
            Chat
          </NavLink>
          <NavLink to="/orders">Orders</NavLink>
          <NavLink to="/profile">Profile</NavLink>
          <NavLink to="/tokens">MCP access</NavLink>
        </nav>
        <div className="who">
          <span className="chip">{profile.diet}</span>
          <span className="email">{profile.email}</span>
          <button className="link" onClick={() => void logout()}>
            Log out
          </button>
        </div>
      </header>
      <main>{children}</main>
    </div>
  );
}
