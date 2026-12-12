import { useId, useRef, useState } from "react";

export type ComboOption = { value: string; label: string; detail?: string };

/** A searchable dropdown: shows every option on focus, narrows as you type, picks with click or Enter. */
export function Combobox({ options, value, onChange, placeholder, label, emptyText }: {
  options: ComboOption[]; value: string; onChange: (value: string) => void;
  placeholder: string; label: string; emptyText: string;
}) {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState(0);
  const listId = useId();
  const box = useRef<HTMLDivElement>(null);
  const selected = options.find((o) => o.value === value);
  const needle = text.trim().toLowerCase();
  const shown = options.filter((o) => !needle || `${o.label} ${o.detail ?? ""}`.toLowerCase().includes(needle)).slice(0, 100);

  const pick = (option: ComboOption) => { onChange(option.value); setText(""); setOpen(false); };

  return (
    <div className="combobox" ref={box}
         onBlur={(e) => { if (!box.current?.contains(e.relatedTarget as Node)) setOpen(false); }}>
      <input className="field" role="combobox" aria-label={label} aria-expanded={open} aria-controls={listId}
             aria-autocomplete="list" placeholder={selected ? `${selected.label}${selected.detail ? ` · ${selected.detail}` : ""}` : placeholder}
             value={text}
             onFocus={() => setOpen(true)}
             onChange={(e) => { setText(e.target.value); setOpen(true); setCursor(0); }}
             onKeyDown={(e) => {
               if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setCursor((c) => Math.min(c + 1, shown.length - 1)); }
               else if (e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(c - 1, 0)); }
               else if (e.key === "Enter" && open && shown[cursor]) { e.preventDefault(); pick(shown[cursor]); }
               else if (e.key === "Escape") setOpen(false);
             }} />
      {open && (
        <ul className="combobox-list" id={listId} role="listbox" aria-label={label}>
          {shown.length === 0 ? <li className="combobox-empty">{options.length ? "No match" : emptyText}</li>
            : shown.map((o, i) => (
              <li key={o.value} role="option" aria-selected={o.value === value} tabIndex={-1}
                  className={i === cursor ? "active" : undefined}
                  onMouseDown={(e) => { e.preventDefault(); pick(o); }}>
                <strong>{o.label}</strong>{o.detail && <span> · {o.detail}</span>}
              </li>
            ))}
        </ul>
      )}
    </div>
  );
}
