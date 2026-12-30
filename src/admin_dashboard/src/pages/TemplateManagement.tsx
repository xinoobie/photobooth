import { useEffect, useState } from "react";
import api from "../api/client";

type FrameItem = {
  id: number;
  name: string;
  description?: string;
  image_path: string;
  category?: string;
  is_enabled: boolean;
  price?: number;
};

type LayoutItem = {
  id: number;
  name: string;
  type: string;
  width: number;
  height: number;
  photo_count: number;
  is_enabled: boolean;
};

export default function TemplateManagement() {
  const [frames, setFrames] = useState<FrameItem[]>([]);
  const [layouts, setLayouts] = useState<LayoutItem[]>([]);
  const [msg, setMsg] = useState("");

  const [frameName, setFrameName] = useState("");
  const [framePath, setFramePath] = useState("frames/custom_frame.png");
  const [frameCategory, setFrameCategory] = useState("wedding");
  const [uploadName, setUploadName] = useState("");
  const [uploadCategory, setUploadCategory] = useState("wedding");
  const [uploadFileName, setUploadFileName] = useState("");
  const [uploadDataUrl, setUploadDataUrl] = useState("");
  const [uploading, setUploading] = useState(false);

  const [layoutName, setLayoutName] = useState("");
  const [layoutType, setLayoutType] = useState("strip");
  const [layoutW, setLayoutW] = useState(1200);
  const [layoutH, setLayoutH] = useState(1800);
  const [layoutPhotos, setLayoutPhotos] = useState(4);

  const load = async () => {
    try {
      const [fr, ly] = await Promise.all([
        api.listCreativeFrames(),
        api.listCreativeLayouts(),
      ]);
      setFrames(fr);
      setLayouts(ly);
    } catch (err) {
      setMsg(String(err));
    }
  };

  useEffect(() => {
    load();
  }, []);

  const onPickFrameFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploadFileName(file.name);
    if (!uploadName.trim()) {
      setUploadName(file.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " "));
    }
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        setUploadDataUrl(reader.result);
      }
    };
    reader.readAsDataURL(file);
  };

  const uploadFrameFile = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!uploadName.trim() || !uploadFileName || !uploadDataUrl) {
      setMsg("Pilih file PNG/WebP/JPG dan isi nama frame terlebih dahulu.");
      return;
    }
    setUploading(true);
    try {
      const res = await api.uploadCreativeFrame({
        name: uploadName.trim(),
        filename: uploadFileName,
        content_base64: uploadDataUrl,
        category: uploadCategory.trim() || "studio",
        is_enabled: true,
      });
      setUploadName("");
      setUploadFileName("");
      setUploadDataUrl("");
      setMsg(`Frame '${res.name}' berhasil diupload (${res.image_path}).`);
      await load();
    } catch (err) {
      setMsg(String(err));
    } finally {
      setUploading(false);
    }
  };

  const addFrame = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!frameName.trim() || !framePath.trim()) return;
    try {
      await api.createCreativeFrame({
        name: frameName.trim(),
        image_path: framePath.trim(),
        category: frameCategory.trim() || "studio",
        is_enabled: true,
      });
      setFrameName("");
      setMsg("Frame registered cleanly.");
      await load();
    } catch (err) {
      setMsg(String(err));
    }
  };

  const addLayout = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!layoutName.trim()) return;
    try {
      await api.createCreativeLayout({
        name: layoutName.trim(),
        type: layoutType,
        width: layoutW,
        height: layoutH,
        photo_count: layoutPhotos,
        is_enabled: true,
      });
      setLayoutName("");
      setMsg("Layout template created.");
      await load();
    } catch (err) {
      setMsg(String(err));
    }
  };

  return (
    <div style={{ padding: 24, display: "flex", flexDirection: "column", gap: 20 }}>
      <div>
        <h2 style={{ margin: 0 }}>Template & Frame Management</h2>
        <p style={{ margin: "4px 0 0", color: "var(--muted-foreground)", fontSize: 13 }}>
          Manage photostrip/collage layouts, frame overlays, and creative branding assets.
        </p>
      </div>

      {msg && (
        <div style={{ padding: 10, borderRadius: 8, background: "var(--card)", border: "1px solid var(--border)", fontSize: 13 }}>
          {msg}
        </div>
      )}

      <section style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, padding: 16 }}>
        <h3 style={{ marginTop: 0 }}>Photo Layouts</h3>
        <form onSubmit={addLayout} style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 14 }}>
          <input value={layoutName} onChange={(e) => setLayoutName(e.target.value)} placeholder="Layout name (e.g., 2x6 Strip 4-Cut)" style={{ padding: 8, borderRadius: 8, border: "1px solid var(--border)" }} />
          <select value={layoutType} onChange={(e) => setLayoutType(e.target.value)} style={{ padding: 8, borderRadius: 8, border: "1px solid var(--border)" }}>
            <option value="strip">Strip</option>
            <option value="single">Single</option>
            <option value="grid">Grid Collage</option>
            <option value="custom">Custom Canvas</option>
          </select>
          <input type="number" value={layoutW} onChange={(e) => setLayoutW(Number(e.target.value))} placeholder="Width" style={{ width: 90, padding: 8, borderRadius: 8, border: "1px solid var(--border)" }} />
          <input type="number" value={layoutH} onChange={(e) => setLayoutH(Number(e.target.value))} placeholder="Height" style={{ width: 90, padding: 8, borderRadius: 8, border: "1px solid var(--border)" }} />
          <input type="number" min={1} max={16} value={layoutPhotos} onChange={(e) => setLayoutPhotos(Number(e.target.value))} placeholder="Photos" style={{ width: 80, padding: 8, borderRadius: 8, border: "1px solid var(--border)" }} />
          <button type="submit" style={{ padding: "8px 14px", borderRadius: 8, border: "none", background: "var(--accent)", color: "#fff", cursor: "pointer", fontWeight: 600 }}>
            Create Layout
          </button>
        </form>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
          <thead>
            <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border)" }}>
              <th style={{ padding: 8 }}>Name</th>
              <th style={{ padding: 8 }}>Type</th>
              <th style={{ padding: 8 }}>Dimensions</th>
              <th style={{ padding: 8 }}>Photos</th>
            </tr>
          </thead>
          <tbody>
            {layouts.map((l) => (
              <tr key={l.id} style={{ borderBottom: "1px solid var(--border)" }}>
                <td style={{ padding: 8, fontWeight: 600 }}>{l.name}</td>
                <td style={{ padding: 8 }}>{l.type}</td>
                <td style={{ padding: 8 }}>{l.width} × {l.height} px</td>
                <td style={{ padding: 8 }}>{l.photo_count}</td>
              </tr>
            ))}
            {layouts.length === 0 && (
              <tr><td colSpan={4} style={{ padding: 12, color: "var(--muted-foreground)" }}>No custom layouts registered yet.</td></tr>
            )}
          </tbody>
        </table>
      </section>

      <section style={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 12, padding: 16 }}>
        <h3 style={{ marginTop: 0 }}>Frames & Overlays</h3>

        <form onSubmit={uploadFrameFile} style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", padding: 12, marginBottom: 14, borderRadius: 10, border: "1px dashed var(--border)" }}>
          <input
            type="file"
            accept="image/png,image/webp,image/jpeg"
            onChange={onPickFrameFile}
            style={{ fontSize: 13 }}
          />
          <input
            value={uploadName}
            onChange={(e) => setUploadName(e.target.value)}
            placeholder="Nama frame baru (mis. Wedding Gold)"
            style={{ padding: 8, borderRadius: 8, border: "1px solid var(--border)", minWidth: 220 }}
          />
          <input
            value={uploadCategory}
            onChange={(e) => setUploadCategory(e.target.value)}
            placeholder="Kategori"
            style={{ width: 130, padding: 8, borderRadius: 8, border: "1px solid var(--border)" }}
          />
          <button
            type="submit"
            disabled={uploading || !uploadDataUrl}
            style={{ padding: "8px 16px", borderRadius: 8, border: "none", background: "var(--accent)", color: "#fff", cursor: uploading ? "wait" : "pointer", fontWeight: 600 }}
          >
            {uploading ? "Uploading..." : "Upload Frame PNG"}
          </button>
          {uploadDataUrl && (
            <img
              src={uploadDataUrl}
              alt="Preview frame"
              style={{ height: 48, width: 36, objectFit: "cover", borderRadius: 6, border: "1px solid var(--border)" }}
            />
          )}
        </form>

        <form onSubmit={addFrame} style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 14 }}>
          <input value={frameName} onChange={(e) => setFrameName(e.target.value)} placeholder="Frame name" style={{ padding: 8, borderRadius: 8, border: "1px solid var(--border)" }} />
          <input value={framePath} onChange={(e) => setFramePath(e.target.value)} placeholder="Relative asset path (.png/.webp)" style={{ padding: 8, borderRadius: 8, border: "1px solid var(--border)", minWidth: 240 }} />
          <input value={frameCategory} onChange={(e) => setFrameCategory(e.target.value)} placeholder="Category" style={{ width: 130, padding: 8, borderRadius: 8, border: "1px solid var(--border)" }} />
          <button type="submit" style={{ padding: "8px 14px", borderRadius: 8, border: "none", background: "var(--accent)", color: "#fff", cursor: "pointer", fontWeight: 600 }}>
            Add Frame
          </button>
        </form>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
          <thead>
            <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border)" }}>
              <th style={{ padding: 8 }}>Name</th>
              <th style={{ padding: 8 }}>Asset Path</th>
              <th style={{ padding: 8 }}>Category</th>
              <th style={{ padding: 8 }}>Status</th>
            </tr>
          </thead>
          <tbody>
            {frames.map((f) => (
              <tr key={f.id} style={{ borderBottom: "1px solid var(--border)" }}>
                <td style={{ padding: 8, fontWeight: 600 }}>{f.name}</td>
                <td style={{ padding: 8, fontFamily: "monospace" }}>{f.image_path}</td>
                <td style={{ padding: 8 }}>{f.category || "-"}</td>
                <td style={{ padding: 8 }}>
                  <button
                    onClick={() => api.updateCreativeFrame(f.id, { is_enabled: !f.is_enabled }).then(load)}
                    style={{ padding: "4px 10px", borderRadius: 6, border: "1px solid var(--border)", cursor: "pointer" }}
                  >
                    {f.is_enabled ? "Enabled" : "Disabled"}
                  </button>
                </td>
              </tr>
            ))}
            {frames.length === 0 && (
              <tr><td colSpan={4} style={{ padding: 12, color: "var(--muted-foreground)" }}>No custom frames registered yet.</td></tr>
            )}
          </tbody>
        </table>
      </section>
    </div>
  );
}
