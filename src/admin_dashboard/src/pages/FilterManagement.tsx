import { useEffect, useState } from "react";
import api from "../api/client";

type CatalogItem = {
  name: string;
  key: string;
  required_master: boolean;
  default_intensity: number;
};

type PresetFilter = {
  id: number;
  name: string;
  key: string;
  description?: string;
  parameters?: Record<string, unknown>;
  is_enabled: boolean;
  order_index: number;
};

export default function FilterManagement() {
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [presets, setPresets] = useState<PresetFilter[]>([]);
  const [status, setStatus] = useState<string>("");
  const [newName, setNewName] = useState("");
  const [newKey, setNewKey] = useState("natural_skin");
  const [newIntensity, setNewIntensity] = useState(0.8);

  const load = async () => {
    try {
      const [cat, list] = await Promise.all([
        api.getFilterCatalog(),
        api.listCreativeFilters(),
      ]);
      setCatalog(cat);
      setPresets(list);
    } catch (err) {
      setStatus(String(err));
    }
  };

  useEffect(() => {
    load();
  }, []);

  const addPreset = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newName.trim()) return;
    try {
      await api.createCreativeFilter({
        name: newName.trim(),
        key: newKey,
        parameters: { intensity: newIntensity },
        is_enabled: true,
      });
      setNewName("");
      setStatus("Filter preset saved.");
      await load();
    } catch (err) {
      setStatus(String(err));
    }
  };

  const toggleFilter = async (f: PresetFilter) => {
    try {
      await api.updateCreativeFilter(f.id, { is_enabled: !f.is_enabled });
      await load();
    } catch (err) {
      setStatus(String(err));
    }
  };

  const updateIntensity = async (f: PresetFilter, intensity: number) => {
    try {
      await api.updateCreativeFilter(f.id, {
        parameters: { ...(f.parameters || {}), intensity },
      });
      await load();
    } catch (err) {
      setStatus(String(err));
    }
  };

  return (
    <div style={{ padding: 24, display: "flex", flexDirection: "column", gap: 20 }}>
      <div>
        <h2 style={{ margin: 0 }}>Filter Management</h2>
        <p style={{ margin: "4px 0 0", color: "var(--muted-foreground)", fontSize: 13 }}>
          Manage algorithmic photo filters, presets, default intensity, and availability.
        </p>
      </div>

      {status && (
        <div style={{ padding: 10, borderRadius: 8, background: "var(--card)", border: "1px solid var(--border)", fontSize: 13 }}>
          {status}
        </div>
      )}

      <section style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, padding: 16 }}>
        <h3 style={{ marginTop: 0 }}>Engine Filter Catalog ({catalog.length} Real Algorithms)</h3>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(190px, 1fr))", gap: 10 }}>
          {catalog.map((item) => (
            <div key={item.key} style={{ padding: 10, borderRadius: 8, border: "1px solid var(--border)" }}>
              <div style={{ fontWeight: 600, fontSize: 14 }}>{item.name}</div>
              <div style={{ fontSize: 11, color: "var(--muted-foreground)" }}>{item.key}</div>
              {item.required_master && (
                <span style={{ display: "inline-block", marginTop: 6, fontSize: 10, padding: "2px 6px", borderRadius: 999, background: "var(--accent)", color: "#fff" }}>
                  Studio Preset
                </span>
              )}
            </div>
          ))}
        </div>
      </section>

      <section style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, padding: 16 }}>
        <h3 style={{ marginTop: 0 }}>Custom Saved Presets</h3>
        <form onSubmit={addPreset} style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 16 }}>
          <input
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            placeholder="Preset name (e.g., Wedding Soft Glow)"
            style={{ padding: 8, borderRadius: 8, border: "1px solid var(--border)", minWidth: 220 }}
          />
          <select
            value={newKey}
            onChange={(e) => setNewKey(e.target.value)}
            style={{ padding: 8, borderRadius: 8, border: "1px solid var(--border)" }}
          >
            {catalog.map((c) => (
              <option key={c.key} value={c.key}>
                {c.name}
              </option>
            ))}
          </select>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 13 }}>
            Intensity: {Math.round(newIntensity * 100)}%
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={newIntensity}
              onChange={(e) => setNewIntensity(Number(e.target.value))}
            />
          </label>
          <button type="submit" style={{ padding: "8px 14px", borderRadius: 8, border: "none", background: "var(--accent)", color: "#fff", cursor: "pointer", fontWeight: 600 }}>
            Add Preset
          </button>
        </form>

        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
          <thead>
            <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border)" }}>
              <th style={{ padding: 8 }}>Name</th>
              <th style={{ padding: 8 }}>Algorithm Key</th>
              <th style={{ padding: 8 }}>Intensity</th>
              <th style={{ padding: 8 }}>Status</th>
            </tr>
          </thead>
          <tbody>
            {presets.map((p) => {
              const intensity = Number((p.parameters && p.parameters.intensity) ?? 1.0);
              return (
                <tr key={p.id} style={{ borderBottom: "1px solid var(--border)" }}>
                  <td style={{ padding: 8, fontWeight: 600 }}>{p.name}</td>
                  <td style={{ padding: 8 }}>{p.key}</td>
                  <td style={{ padding: 8 }}>
                    <input
                      type="range"
                      min={0}
                      max={1}
                      step={0.1}
                      value={intensity}
                      onChange={(e) => updateIntensity(p, Number(e.target.value))}
                    />{" "}
                    {Math.round(intensity * 100)}%
                  </td>
                  <td style={{ padding: 8 }}>
                    <button
                      onClick={() => toggleFilter(p)}
                      style={{ padding: "4px 10px", borderRadius: 6, border: "1px solid var(--border)", cursor: "pointer" }}
                    >
                      {p.is_enabled ? "Enabled" : "Disabled"}
                    </button>
                  </td>
                </tr>
              );
            })}
            {presets.length === 0 && (
              <tr>
                <td colSpan={4} style={{ padding: 12, color: "var(--muted-foreground)" }}>
                  No custom presets saved yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </section>
    </div>
  );
}
