import { useEffect, useState } from "react";
import api from "../api/client";

type PaymentConfigState = {
  policy: string;
  active_provider: string;
  allowed_providers: string[];
  production_mode: boolean;
  providers: Record<string, Record<string, unknown>>;
  recent_errors: Array<Record<string, unknown>>;
};

export default function PaymentManagement() {
  const [cfg, setCfg] = useState<PaymentConfigState | null>(null);
  const [selected, setSelected] = useState("midtrans");
  const [message, setMessage] = useState("");

  const load = async () => {
    try {
      const data = await api.getPaymentConfig();
      setCfg(data);
      setSelected(data.active_provider);
    } catch (err) {
      setMessage(String(err));
    }
  };

  useEffect(() => {
    load();
  }, []);

  const saveProvider = async () => {
    setMessage("");
    try {
      const updated = await api.updatePaymentConfig(selected);
      setCfg(updated);
      setMessage(`Active provider updated to '${updated.active_provider}' (PID-2 Option A).`);
    } catch (err) {
      setMessage(String(err));
    }
  };

  return (
    <div style={{ padding: 24, display: "flex", flexDirection: "column", gap: 20 }}>
      <div>
        <h2 style={{ margin: 0 }}>Payment Management</h2>
        <p style={{ margin: "4px 0 0", color: "var(--muted-foreground)", fontSize: 13 }}>
          PID-2 Option A: Single Active Payment Provider. Credentials are managed strictly via server environment (.env), never stored in frontend code.
        </p>
      </div>

      {message && (
        <div style={{ padding: 10, borderRadius: 8, background: "var(--card)", border: "1px solid var(--border)", fontSize: 13 }}>
          {message}
        </div>
      )}

      {cfg && (
        <>
          <section style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, padding: 16 }}>
            <h3 style={{ marginTop: 0 }}>Active Provider Selection</h3>
            <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
              <select
                value={selected}
                onChange={(e) => setSelected(e.target.value)}
                style={{ padding: "8px 12px", borderRadius: 8, border: "1px solid var(--border)", minWidth: 200 }}
              >
                {cfg.allowed_providers.map((p) => (
                  <option key={p} value={p} disabled={cfg.production_mode && p === "simulation"}>
                    {p.toUpperCase()} {cfg.production_mode && p === "simulation" ? "(Blocked in Production)" : ""}
                  </option>
                ))}
              </select>
              <button
                onClick={saveProvider}
                style={{ padding: "8px 16px", borderRadius: 8, border: "none", background: "var(--accent)", color: "#fff", cursor: "pointer", fontWeight: 600 }}
              >
                Apply Single Active Provider
              </button>
              <span style={{ fontSize: 12, color: "var(--muted-foreground)" }}>
                Environment: <strong>{cfg.production_mode ? "PRODUCTION (Fail-Closed)" : "DEVELOPMENT"}</strong>
              </span>
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", gap: 12, marginTop: 16 }}>
              {Object.entries(cfg.providers).map(([name, info]) => (
                <div key={name} style={{ padding: 12, borderRadius: 10, border: cfg.active_provider === name ? "2px solid var(--accent)" : "1px solid var(--border)" }}>
                  <div style={{ fontWeight: 700, textTransform: "uppercase", fontSize: 13 }}>
                    {name} {cfg.active_provider === name ? "• ACTIVE" : ""}
                  </div>
                  <pre style={{ margin: "8px 0 0", fontSize: 11, color: "var(--muted-foreground)", whiteSpace: "pre-wrap" }}>
                    {JSON.stringify(info, null, 2)}
                  </pre>
                </div>
              ))}
            </div>
          </section>

          <section style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, padding: 16 }}>
            <h3 style={{ marginTop: 0 }}>Recent Payment Errors & Rejections</h3>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
              <thead>
                <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border)" }}>
                  <th style={{ padding: 8 }}>Order Ref</th>
                  <th style={{ padding: 8 }}>Provider</th>
                  <th style={{ padding: 8 }}>Event</th>
                  <th style={{ padding: 8 }}>Reason</th>
                  <th style={{ padding: 8 }}>Timestamp</th>
                </tr>
              </thead>
              <tbody>
                {cfg.recent_errors.map((err, idx) => (
                  <tr key={idx} style={{ borderBottom: "1px solid var(--border)" }}>
                    <td style={{ padding: 8, fontFamily: "monospace" }}>{String(err.order_ref || "-")}</td>
                    <td style={{ padding: 8 }}>{String(err.provider_id || "-")}</td>
                    <td style={{ padding: 8 }}>{String(err.event_type || "-")}</td>
                    <td style={{ padding: 8 }}>{String(err.validation_reason || err.validation_status || "-")}</td>
                    <td style={{ padding: 8 }}>{String(err.received_at || "-")}</td>
                  </tr>
                ))}
                {cfg.recent_errors.length === 0 && (
                  <tr><td colSpan={5} style={{ padding: 12, color: "var(--muted-foreground)" }}>No recent payment errors recorded.</td></tr>
                )}
              </tbody>
            </table>
          </section>
        </>
      )}
    </div>
  );
}
