import React, { useEffect, useMemo, useRef, useState } from "react";

import Sheet from "../../components/Sheet";
import Icon from "../../components/Icon";
import { taskDocsUrl } from "../../constants";
import { fieldFromOption } from "../../utils.jsx";
import { buildTaskOptionSeed } from "./taskOptions.js";
import { WEEKDAYS } from "../automations/schedule.mjs";
import { triggerFromChoice } from "../automations/workflow.mjs";
import { jobInfo, needsOwnerApproval, runOptions, splitOptions } from "./catalog.mjs";

// One job: what it does, the choices that matter, and three ways to run it:
// preview (changes nothing), apply, or on a schedule.
export default function JobSheet({ task, initialOptions, open, onOpenChange, isOwner, onRun, onSchedule, busy }) {
  const info = jobInfo(task);
  const [values, setValues] = useState(() => buildTaskOptionSeed(task, initialOptions || {}));
  const [showMore, setShowMore] = useState(false);
  const [step, setStep] = useState("choose"); // choose | confirm-apply | schedule
  const [backupFirst, setBackupFirst] = useState(true);
  const [when, setWhen] = useState({ every: "week", weekday: 0, time: "03:00", apply: false });
  const { main, more } = useMemo(() => splitOptions(task), [task]);
  const approved = Boolean(task.policy?.allow_dangerous);
  const canApply = isOwner || approved;
  const unavailable = task.available === false;
  const hasBackup = (task.options || []).some((o) => o.key === "backup_first");
  const changes = info.kind === "changes";
  // A backup that also deletes older backups asks first, like any live change.
  const prunes = info.kind === "action" && Boolean(values.keep);
  // A backup writes to Mealie's server, so an editor needs an owner's approval
  // for it too; without one the server answers 403.
  const needsApproval = needsOwnerApproval(info.kind, canApply);
  // Said in the sheet, not in a tooltip: phones and keyboards can't reach one
  // on a disabled button.
  const waitsForOwner = !unavailable && !canApply && (changes || needsApproval);
  const approvalNote = waitsForOwner ? "An owner has to approve changes from this job." : "";
  const approvalNoteId = approvalNote ? "job-approval-note" : undefined;

  // The footer's buttons replace each other between steps; keep focus on the
  // new step's main button instead of losing it to the page.
  const primaryRef = useRef(null);
  const firstStep = useRef(true);
  useEffect(() => {
    if (firstStep.current) {
      firstStep.current = false;
      return;
    }
    primaryRef.current?.focus();
  }, [step]);

  const setValue = (key, value) => setValues((prev) => ({ ...prev, [key]: value }));
  const fields = (options) => options.map((option) => fieldFromOption(option, values[option.key], setValue, values));

  function start(apply) {
    const options = runOptions(task, values, { apply });
    if (apply && hasBackup) options.backup_first = backupFirst;
    onRun(task, options, { confirmed: apply && isOwner });
  }

  function schedule() {
    const apply = changes ? when.apply : true;
    const options = runOptions(task, values, { apply });
    for (const key of ["dry_run", "backup_first", "apply_cleanups"]) delete options[key];
    onSchedule(task, {
      name: info.title,
      enabled: true,
      trigger: triggerFromChoice({ every: when.every, time: when.time, weekday: when.weekday }),
      mode: apply ? "apply" : "preview",
      backup_first: true,
      stop_on_error: true,
      steps: [{ task_id: task.task_id, options }],
    });
  }

  return (
    <Sheet
      open={open}
      onOpenChange={onOpenChange}
      className="job-sheet"
      head={
        <div className="job-sheet-title">
          <span className="job-icon"><Icon name={info.icon} /></span>
          <div>
            <Sheet.Title>{info.title}</Sheet.Title>
            <p id="job-sheet-blurb" className="muted">{info.blurb}</p>
            <a className="job-docs-link" href={taskDocsUrl(task.task_id)} target="_blank" rel="noreferrer">
              <Icon name="external" /> More about this job
            </a>
          </div>
        </div>
      }
      closeButton="icon"
      aria-describedby="job-sheet-blurb"
      footerClassName="job-actions"
      footer={
        <>
          {step === "choose" ? (
            <>
              <button type="button" className="ghost" onClick={() => setStep("schedule")} disabled={unavailable}>
                <Icon name="calendar" /> Run automatically…
              </button>
              <div className="job-actions-main">
                {changes ? (
                  <>
                    <button
                      type="button"
                      className="ghost"
                      onClick={() => setStep("confirm-apply")}
                      disabled={unavailable || !canApply || busy}
                      aria-describedby={approvalNoteId}
                    >
                      Apply now…
                    </button>
                    <button ref={primaryRef} type="button" className="primary" onClick={() => start(false)} disabled={unavailable || busy}>
                      <Icon name="eye" /> Preview
                    </button>
                  </>
                ) : (
                  <button
                    ref={primaryRef}
                    type="button"
                    className="primary"
                    onClick={() => (prunes ? setStep("confirm-apply") : start(true))}
                    disabled={unavailable || busy || needsApproval}
                    aria-describedby={approvalNoteId}
                  >
                    <Icon name={info.kind === "check" ? "shield" : "play"} /> {info.kind === "check" ? "Run check" : prunes ? "Run now…" : "Run now"}
                  </button>
                )}
              </div>
            </>
          ) : null}
          {step === "confirm-apply" ? (
            <>
              <button type="button" className="ghost" onClick={() => setStep("choose")}>Back</button>
              <button ref={primaryRef} type="button" className="primary danger-ish" onClick={() => start(true)} disabled={busy}>
                <Icon name="zap" /> {prunes ? "Back up and remove" : "Apply changes"}
              </button>
            </>
          ) : null}
          {step === "schedule" ? (
            <>
              <button type="button" className="ghost" onClick={() => setStep("choose")}>Back</button>
              <button
                ref={primaryRef}
                type="button"
                className="primary"
                onClick={schedule}
                disabled={busy || (changes && when.apply && !isOwner) || needsApproval}
                aria-describedby={needsApproval ? approvalNoteId : undefined}
              >
                <Icon name="calendar" /> Save automation
              </button>
            </>
          ) : null}
        </>
      }
      after={
        <>
          {approvalNote && (step === "choose" || needsApproval) ? (
            <p id={approvalNoteId} className="job-footnote muted tiny">{approvalNote}</p>
          ) : null}
          {changes && step === "choose" ? (
            <p className="job-footnote muted tiny">
              A preview shows what would change and changes nothing.{canApply ? " You can apply it from there." : ""}
            </p>
          ) : null}
        </>
      }
    >
      {unavailable ? <p className="danger-text">{task.unavailable_reason || "This job isn't available right now."}</p> : null}
      {task.task_id === "reimport-recipes" ? (
        <p className="job-caution">
          <Icon name="alert-triangle" /> Replaces each recipe's name, ingredients, steps, times and nutrition with what the website has now. Edits you made to those are lost; tags, categories and favorites stay.
        </p>
      ) : null}

      {main.length ? <div className="option-grid job-choices">{fields(main)}</div> : null}

      {more.length ? (
        <details className="job-more" open={showMore} onToggle={(e) => setShowMore(e.currentTarget.open)}>
          <summary>More options ({more.length})</summary>
          <div className="option-grid option-grid-advanced">{fields(more)}</div>
        </details>
      ) : null}

      {step === "confirm-apply" ? (
        <section className="job-confirm" aria-live="polite">
          <h4><Icon name="zap" /> {prunes ? "Back up and remove older backups?" : "Apply changes to Mealie?"}</h4>
          <p className="muted">
            {prunes
              ? `This makes a new backup, then deletes older backups CookDex made, keeping the newest ${values.keep}. Deleted backups can't be brought back.`
              : changes
                ? "This makes the changes right away, without a review step. To see them first, run a preview instead."
                : "This runs now."}
          </p>
          {hasBackup ? (
            <label className="field checkbox-field">
              <input type="checkbox" checked={backupFirst} onChange={(e) => setBackupFirst(e.target.checked)} />
              <span>Back up Mealie first (recommended)</span>
            </label>
          ) : null}
        </section>
      ) : null}

      {step === "schedule" ? (
        <section className="job-schedule">
          <h4><Icon name="calendar" /> Run it automatically</h4>
          <div className="job-schedule-row">
            <select aria-label="How often" value={when.every} onChange={(e) => setWhen((w) => ({ ...w, every: e.target.value }))}>
              <option value="day">Every day</option>
              <option value="week">Every week</option>
            </select>
            {when.every === "week" ? (
              <select aria-label="Day" value={when.weekday} onChange={(e) => setWhen((w) => ({ ...w, weekday: Number(e.target.value) }))}>
                {WEEKDAYS.map((day, index) => <option key={day} value={index}>on {day}</option>)}
              </select>
            ) : null}
            <input type="time" aria-label="Time" value={when.time} onChange={(e) => setWhen((w) => ({ ...w, time: e.target.value }))} />
          </div>
          {changes ? (
            <fieldset className="job-schedule-mode">
              <legend className="muted tiny">Each time it runs</legend>
              <label>
                <input type="radio" name="schedule-mode" checked={!when.apply} onChange={() => setWhen((w) => ({ ...w, apply: false }))} />
                <span><strong>Preview</strong> <span className="muted">and let me review what it finds</span></span>
              </label>
              <label>
                <input type="radio" name="schedule-mode" checked={when.apply} onChange={() => setWhen((w) => ({ ...w, apply: true }))} />
                <span>
                  <strong>Apply</strong> <span className="muted">the changes on its own, with a backup first</span>
                  <span className="tiny muted"> · {isOwner ? "you'll be asked to approve this once" : "only an owner can set this up"}</span>
                </span>
              </label>
            </fieldset>
          ) : null}
          <p className="muted tiny">It becomes an automation. Find it under Automations, where you can add more steps, pause it or remove it.</p>
        </section>
      ) : null}
    </Sheet>
  );
}
