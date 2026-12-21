import { useEffect, useState } from "react";
import { api, type ApiToken } from "../api";

function Copyable({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="copyable">
      <pre>{text}</pre>
      <button
        onClick={() => {
          void navigator.clipboard.writeText(text);
          setCopied(true);
          setTimeout(() => setCopied(false), 1200);
        }}
      >
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

/** Personal tokens for using Twiggy from other MCP clients (Cursor, Claude Desktop, …). */
export default function TokensPage() {
  const [tokens, setTokens] = useState<ApiToken[]>([]);
  const [name, setName] = useState("My laptop");
  const [created, setCreated] = useState<ApiToken | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () => api<ApiToken[]>("/api/tokens").then(setTokens);
  useEffect(() => {
    void load();
  }, []);

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      setCreated(await api<ApiToken>("/api/tokens", { method: "POST", body: { name } }));
      await load();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  async function revoke(id: string) {
    await api(`/api/tokens/${id}`, { method: "DELETE" });
    if (created?.id === id) setCreated(null);
    await load();
  }

  const url = `${window.location.origin}/mcp`;
  const token = created?.token ?? "twg_…";
  const cursor = JSON.stringify(
    { mcpServers: { twiggy: { url, headers: { Authorization: `Bearer ${token}` } } } },
    null,
    2,
  );
  const claude = JSON.stringify(
    {
      mcpServers: {
        twiggy: { command: "npx", args: ["mcp-remote", url, "--header", `Authorization: Bearer ${token}`] },
      },
    },
    null,
    2,
  );

  return (
    <div className="page narrow">
      <h2>MCP access</h2>
      <p className="muted">
        Twiggy is also a remote MCP server. Any MCP client can search, fill your cart and order as you, with the
        same diet, allergy and budget rules applied on the server.
      </p>

      <form className="card form inline" onSubmit={create}>
        <label>
          Token name
          <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={60} />
        </label>
        <button className="primary">Create token</button>
      </form>
      {error && <div className="error">{error}</div>}

      {created?.token && (
        <div className="card created">
          <strong>Copy your token now: it won't be shown again.</strong>
          <Copyable text={created.token} />
        </div>
      )}

      <h3>Cursor</h3>
      <p className="muted small">~/.cursor/mcp.json</p>
      <Copyable text={cursor} />
      <h3>Claude Desktop</h3>
      <p className="muted small">claude_desktop_config.json (through the mcp-remote bridge)</p>
      <Copyable text={claude} />

      <h3>Your tokens</h3>
      {tokens.length === 0 ? (
        <p className="muted">None yet.</p>
      ) : (
        <table className="tokens">
          <thead>
            <tr>
              <th>Name</th>
              <th>Created</th>
              <th>Expires</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {tokens.map((t) => (
              <tr key={t.id} className={t.revoked_at ? "revoked" : ""}>
                <td>{t.name}</td>
                <td>{new Date(t.created_at).toLocaleDateString()}</td>
                <td>{t.expires_at ? new Date(t.expires_at).toLocaleDateString() : "never"}</td>
                <td>
                  {t.revoked_at ? (
                    "revoked"
                  ) : (
                    <button className="link danger" onClick={() => void revoke(t.id)}>
                      Revoke
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
