import { useEffect, useState } from "react";
import { api, type AuditLogEntry } from "../api/client";

export default function AuditLogs() {
  const [entries, setEntries] = useState<AuditLogEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionFilter, setActionFilter] = useState("");
  const [targetFilter, setTargetFilter] = useState("");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const data = await api.listAuditLogs({
        action: actionFilter.trim() || undefined,
        target_type: targetFilter.trim() || undefined,
        limit: 100,
      });
      setEntries(data);
    } catch {
      setError("Gagal memuat audit log (memerlukan role Owner atau Admin).");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  return (
    <div>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 16,
          flexWrap: "wrap",
          gap: 12,
        }}
      >
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 600 }}>Audit Logs</h2>
          <p style={{ margin: 0, fontSize: 13, color: "var(--muted-foreground)" }}>
            Catatan keamanan & perubahan sensitif (login, pengguna, paket, transaksi, sistem).
          </p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <input
            value={actionFilter}
            onChange={(e) => setActionFilter(e.target.value)}
            placeholder="Filter action (mis. user.created)"
            style={{ padding: "6px 10px", borderRadius: 8, border: "1px solid var(--border)", fontSize: 13 }}
          />
          <input
            value={targetFilter}
            onChange={(e) => setTargetFilter(e.target.value)}
            placeholder="Target (user, package, ...)"
            style={{ padding: "6px 10px", borderRadius: 8, border: "1px solid var(--border)", fontSize: 13 }}
          />
          <button
            onClick={load}
            style={{
              padding: "6px 14px",
              borderRadius: 8,
              border: "none",
              background: "var(--accent)",
              color: "white",
              fontWeight: 600,
              cursor: "pointer",
              fontSize: 13,
            }}
          >
            Refresh
          </button>
        </div>
      </div>

      {error ? (
        <div style={{ color: "var(--red)", marginBottom: 12, fontSize: 13 }}>{error}</div>
      ) : null}

      <div style={{ border: "1px solid var(--border)", borderRadius: 12, overflow: "hidden" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
          <thead>
            <tr style={{ background: "var(--card)", borderBottom: "2px solid var(--border)", textAlign: "left" }}>
              <th style={{ padding: 10 }}>Waktu (UTC)</th>
              <th style={{ padding: 10 }}>Actor</th>
              <th style={{ padding: 10 }}>Action</th>
              <th style={{ padding: 10 }}>Target</th>
              <th style={{ padding: 10 }}>Details</th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={5} style={{ padding: 16, textAlign: "center", color: "var(--muted-foreground)" }}>
                  Memuat…
                </td>
              </tr>
            ) : entries.length === 0 ? (
              <tr>
                <td colSpan={5} style={{ padding: 16, textAlign: "center", color: "var(--muted-foreground)" }}>
                  Belum ada catatan audit.
                </td>
              </tr>
            ) : (
              entries.map((entry) => (
                <tr key={entry.id} style={{ borderBottom: "1px solid var(--border)" }}>
                  <td style={{ padding: 10, whiteSpace: "nowrap", fontSize: 12, color: "var(--muted-foreground)" }}>
                    {entry.created_at ? entry.created_at.replace("T", " ").slice(0, 19) : "-"}
                  </td>
                  <td style={{ padding: 10, fontWeight: 600 }}>
                    {entry.username || (entry.user_id ? `#${entry.user_id}` : "system")}
                  </td>
                  <td style={{ padding: 10 }}>
                    <span
                      style={{
                        padding: "2px 8px",
                        borderRadius: 6,
                        background: "var(--card)",
                        border: "1px solid var(--border)",
                        fontSize: 12,
                        fontWeight: 600,
                      }}
                    >
                      {entry.action}
                    </span>
                  </td>
                  <td style={{ padding: 10, fontSize: 12 }}>
                    {entry.target_type || "-"}
                    {entry.target_id != null ? ` #${entry.target_id}` : ""}
                  </td>
                  <td style={{ padding: 10, fontSize: 12, fontFamily: "monospace", maxWidth: 420, overflowWrap: "anywhere" }}>
                    {JSON.stringify(entry.details)}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
