import { ReactNode, useEffect, useRef, useState } from "react";
import { code, CodeOverview, migration } from "../../api/client";
import { Alert, Card, Help } from "../../components/ui";

/** The code files of a project: what Analyze found, which files are converted, add files, read a file. */
export function CodeFilesPanel({ name, onChanged, middle, fromDb }: { name: string; onChanged?: () => void; middle?: ReactNode; fromDb?: boolean }) {
  const [d, setD] = useState<CodeOverview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState("");
  const [text, setText] = useState<{ text: string; truncated: string } | null>(null);
  const picker = useRef<HTMLInputElement>(null);

  useEffect(() => {
    code.overview(name).then(setD).catch((e) => setError(e.message));
  }, [name]);
  useEffect(() => {
    setText(null);
    if (open) code.read(name, open).then(setText).catch((e) => setError(e.message));
  }, [name, open]);

  async function run(job: () => Promise<CodeOverview>) {
    setBusy(true);
    setError("");
    try {
      setD(await job());
      onChanged?.();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  if (!d) return error ? <Alert kind="bad">{error}</Alert> : <p className="muted">Loading…</p>;
  const ticked = d.code.filter((c) => c.process).map((c) => c.file);
  const toggle = (file: string, on: boolean) => run(() => code.select(name, on ? [...ticked, file] : ticked.filter((f) => f !== file)));
  const ov = d.overview;
  const addFiles = (
    <div className="row" style={{ marginTop: 8 }}>
      <input ref={picker} type="file" multiple style={{ maxWidth: 420 }} />
      <button className="btn primary" disabled={busy} onClick={() => {
        const files = Array.from(picker.current?.files ?? []);
        if (files.length) run(() => code.add(name, files)).then(() => { if (picker.current) picker.current.value = ""; });
      }}>Add the files</button>
    </div>
  );
  return (
    <>
      {error && <Alert kind="bad">{error}</Alert>}
      <Card>
        <h2>Code overview</h2>
        {ov ? (
          <>
            <p><b>{ov.files} files</b> · {ov.lines.toLocaleString()} lines · {ov.tables} tables · {ov.procedures} procedures · {ov.views} views · {ov.functions} functions{ov.schemas?.length ? ` · schemas: ${ov.schemas.join(", ")}` : ""}</p>
            {ov.headline && <p className="muted">{ov.headline}</p>}
            {ov.file && <a className="btn" href={migration.overviewFileUrl(name)}>📘 Open the code overview (structure, tables, procedures, data flows)</a>}
          </>
        ) : (
          <Help>Run the analysis to get a description of the code base: structure, tables, procedures, data flows and what needs attention.</Help>
        )}
      </Card>

      {middle}

      <Card>
        <h2>Choose the code files to analyze and convert</h2>
        {d.code.length === 0 ? (
          <Alert>None of the files in the project is a code file this source can convert. Add files below.</Alert>
        ) : (
          <>
            <div className="row" style={{ marginBottom: 10 }}>
              <button className="btn" disabled={busy || ticked.length === d.code.length} onClick={() => run(() => code.select(name, d.code.map((c) => c.file)))}>Process all</button>
              <button className="btn" disabled={busy || ticked.length === 0} onClick={() => run(() => code.select(name, []))}>Process none</button>
              <span className="muted">{ticked.length} of {d.code.length} code files will be analyzed and converted.</span>
            </div>
            {ticked.length === 0 && <Alert kind="bad">No code file is ticked: there is nothing to analyze or convert.</Alert>}
            <div className="wrap-x" style={{ maxHeight: 360, overflowY: "auto" }}>
              <table>
                <thead><tr><th style={{ width: 80 }}>Process</th><th>File</th><th className="num">Size (KB)</th><th /></tr></thead>
                <tbody>
                  {d.code.map((c) => (
                    <tr key={c.file}>
                      <td className="c"><input type="checkbox" checked={c.process} disabled={busy} onChange={(e) => toggle(c.file, e.target.checked)} /></td>
                      <td>{c.file}</td>
                      <td className="num">{c.size_kb}</td>
                      <td><button className="btn link" onClick={() => setOpen(open === c.file ? "" : c.file)}>{open === c.file ? "Hide" : "Read"}</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
        {open && (
          <div style={{ marginTop: 14 }}>
            <h2 style={{ fontSize: 15 }}>{open}</h2>
            {text ? <pre className="sql" style={{ maxHeight: 360, overflow: "auto" }}>{text.text}{text.truncated ? "\n… (only the start is shown)" : ""}</pre> : <p className="muted">Loading…</p>}
          </div>
        )}
      </Card>

      <Card>
        {fromDb ? (
          <details>
            <summary><b>Optional: also add code files</b></summary>
            {addFiles}
          </details>
        ) : (
          <>
            <h2>Add files</h2>
            {addFiles}
          </>
        )}
        {d.other.length > 0 && (
          <details style={{ marginTop: 14 }}>
            <summary className="muted">Other files in the project ({d.other.length}): kept, not converted</summary>
            <Help>WishBridge converts code (SQL scripts, ETL packages). Data files and documents are kept in the project but are not analyzed or converted. The data itself is copied in the data migration: read from the database, or from exported files in a Databricks volume.</Help>
            <table><tbody>{d.other.map((o) => <tr key={o.file}><td>{o.file}</td><td className="num">{o.size_kb} KB</td></tr>)}</tbody></table>
          </details>
        )}
      </Card>
    </>
  );
}
