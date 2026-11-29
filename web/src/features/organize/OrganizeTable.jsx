import React from "react";

// Markup the Organize lists share (tags and the like, foods and units,
// labels), so a change to one row or chip changes all of them.

/** The "Show" chips above a list: All, Suggested merges, Unused... */
export function FilterChips({ options, value, onChange }) {
  return (
    <div className="chip-row" role="group" aria-label="Show">
      {options.map((option) => (
        <button
          key={option.id}
          type="button"
          className={`chip-btn${value === option.id ? " active" : ""}`}
          aria-pressed={value === option.id}
          onClick={() => onChange(option.id)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

/** The column headings of an Organize table. */
export function TableHead({ name, count }) {
  return (
    <div className="organize-row organize-row-head" role="row">
      <span role="columnheader">{name}</span>
      <span role="columnheader" className="num">{count}</span>
      <span role="columnheader">Suggestion</span>
      <span role="columnheader" className="sr-only">Actions</span>
    </div>
  );
}

/**
 * A row with a staged change: what it becomes, and Undo. `op` marks an
 * existing item's change (merge, delete...); new items leave it out.
 */
export function StagedRow({ op, count, onUndo, children }) {
  return (
    <div className={`organize-row is-staged${op ? ` staged-${op}` : ""}`} role="row">
      <span role="cell" className="organize-name">{children}</span>
      <span role="cell" className="num">{count}</span>
      <span role="cell" />
      <span role="cell" className="organize-actions">
        <button type="button" className="ghost small" onClick={onUndo}>Undo</button>
      </span>
    </div>
  );
}
