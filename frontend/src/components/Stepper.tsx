export type StepDef = { key: string; label: string; hint?: string; done?: boolean; disabled?: boolean };

export function Stepper({ steps, value, onChange }: { steps: StepDef[]; value: string; onChange: (k: string) => void }) {
  return (
    <div className="stepper">
      {steps.map((s, i) => (
        <button key={s.key} className={`step ${s.key === value ? "active" : ""} ${s.done ? "done" : ""}`} disabled={s.disabled} onClick={() => onChange(s.key)}>
          <span className="n">{s.done ? "✓" : i + 1}</span>
          <span>
            {s.label}
            {s.hint && <small>{s.hint}</small>}
          </span>
        </button>
      ))}
    </div>
  );
}
