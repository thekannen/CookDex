import React, { useEffect, useMemo, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { formatDistanceToNow } from "date-fns";

import Icon from "../../components/Icon";
import { api } from "../../utils.jsx";
import { ReviewSheet, useRunResult } from "../run-results/RunResultPanel";
import KeptRecipes from "./KeptRecipes";
import ActivityList from "../activity/ActivityList";
import { useJobRunner } from "../tools/useJobRunner";
import LoadError from "../../components/LoadError";
import RunSheet from "../activity/RunSheet";
import StopRunButton from "../activity/StopRunButton";
import { collectItems, filterCollected, runWasPreview, withoutKept } from "../run-results/model.mjs";
import { describeStep, stepHeading } from "./scanProgress.mjs";
import MissingList from "./MissingList";

const FINISHED = new Set(["succeeded", "failed", "canceled"]);

const SCORE_PART_LABELS = {
  category: "Categorized",
  tags: "Tagged",
  ingredients: "Ingredients linked",
  yield: "Servings set",
};

const SEVERITY_ICON = { high: "alertTriangle", medium: "info", low: "tag" };

function findingTitle(finding) {
  if (finding.count === 1 && finding.title_one) return finding.title_one;
  return String(finding.title || "").replace("{n}", String(finding.count));
}

function useLibrary(poll) {
  return useQuery({
    queryKey: ["library"],
    queryFn: () => api("/library"),
    refetchInterval: poll ? 2000 : false,
  });
}

function useRun(runId) {
  return useQuery({
    queryKey: ["run", runId],
    queryFn: () => api(`/runs/${runId}`),
    enabled: Boolean(runId),
    refetchInterval: (query) => (FINISHED.has(query.state.data?.status) ? false : 1500),
  });
}

// Home page: how complete the library is, and a short list of what needs
// attention, each with the one action that fixes it.
export default function LibraryPage({
  isOwner, canApplyCleanup, tasks = [], taskTitle, onOpenTask, onNavigate, onConfirm, onSetup, onRunsChanged, onNotice, onError,
}) {
  const queryClient = useQueryClient();
  const [applyRunId, setApplyRunId] = useState("");
  const [review, setReview] = useState(null); // { runId, groups }
  const [missingList, setMissingList] = useState(""); // a coverage dimension
  // Findings like "no category" open their job right here, not on another page.
  const jobs = useJobRunner({ tasks, isOwner, taskTitle, onConfirm, onNotice, onError });

  // Coming back while a cleanup is still being applied keeps the findings
  // locked, as Organize does, instead of offering them again mid-apply.
  useEffect(() => {
    let active = true;
    api("/runs")
      .then((payload) => {
        const run = (payload?.items || []).find(
          (r) => r.task_id === "clean-recipes" && !FINISHED.has(r.status) && !runWasPreview(r),
        );
        if (active && run) setApplyRunId((current) => current || run.run_id);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const applyRun = useRun(applyRunId);
  const applying = Boolean(applyRunId) && !FINISHED.has(applyRun.data?.status);
  const [polling, setPolling] = useState(false);
  const library = useLibrary(polling || applying);
  const data = library.data;

  useEffect(() => {
    setPolling(Boolean(data?.scanning));
    onRunsChanged?.();
  }, [data?.scanning, data?.last_scanned_at]);

  const scan = useMutation({
    mutationFn: () => api("/library/scan", { method: "POST" }),
    onSuccess: () => {
      setPolling(true);
      queryClient.invalidateQueries({ queryKey: ["library"] });
      queryClient.invalidateQueries({ queryKey: ["runs"] });
    },
    onError: (exc) => onError?.(exc),
  });

  // After applying fixes, scan again so the list reflects what's left.
  useEffect(() => {
    if (!applyRunId || !FINISHED.has(applyRun.data?.status)) return;
    setApplyRunId("");
    if (applyRun.data.status === "succeeded") {
      onNotice?.("Changes applied. Checking the library again.", { tone: "success" });
    } else {
      onNotice?.("Applying changes didn't finish. Open it under Recent activity to see why.", { tone: "warning" });
    }
    scan.mutate();
  }, [applyRunId, applyRun.data?.status]);

  const scanning = Boolean(data?.scanning) || scan.isPending;

  if (library.isLoading) {
    return <section className="library"><p className="muted">Loading your library…</p></section>;
  }

  if (library.isError && !data) {
    return (
      <section className="library">
        <LoadError what="your library" error={library.error} onRetry={() => library.refetch()} retrying={library.isFetching} />
      </section>
    );
  }

  if (data && !data.connected) {
    return (
      <section className="library">
        <div className="library-empty">
          <Icon name="link" />
          <h2>Connect Mealie to get started</h2>
          <p className="muted">
            CookDex works on your Mealie library. {isOwner ? "It takes a minute." : "Ask an owner to connect it in Settings."}
          </p>
          {isOwner ? <button type="button" className="primary" onClick={onSetup}>Set up</button> : null}
        </div>
      </section>
    );
  }

  const neverScanned = !data?.last_scanned_at;
  const findings = data?.findings || [];

  return (
    <section className="library">
      <header className="library-head">
        <div>
          <h2>Your library</h2>
          <p className="muted">
            {data?.last_scanned_at
              ? data?.recipes
                ? `${data.recipes.toLocaleString()} recipes`
                : "No recipes yet"
              : "Not scanned yet"}
            {data?.last_scanned_at ? ` · checked ${formatDistanceToNow(new Date(data.last_scanned_at), { addSuffix: true })}` : ""}
          </p>
        </div>
        <button type="button" className="ghost" onClick={() => scan.mutate()} disabled={scanning || applying}>
          <Icon name={scanning ? "loader" : "refresh"} className={scanning ? "spin" : ""} />
          {scanning ? "Scanning…" : "Scan again"}
        </button>
      </header>

      {scanning && data?.scan_steps?.length ? <ScanProgress steps={data.scan_steps} onError={onError} /> : null}

      {applying ? (
        applyRun.data?.status === "queued" ? (
          <p className="library-banner" role="status">
            <Icon name="clock" /> {applyRun.data.waiting?.message || "Waiting to start"}. Your changes go through after that, with a Mealie backup first.
          </p>
        ) : (
          <p className="library-banner" role="status"><Icon name="loader" className="spin" /> Applying the changes you selected. A Mealie backup runs first.</p>
        )
      ) : null}

      {neverScanned && !scanning ? (
        <div className="library-empty">
          <Icon name="search" />
          <h2>Scan your library</h2>
          <p className="muted">CookDex looks for pages that aren't recipes, duplicates, messy names and missing details. It's a preview; nothing in Mealie changes.</p>
          <button type="button" className="primary" onClick={() => scan.mutate()}>Scan my library</button>
        </div>
      ) : data?.last_scanned_at && !data?.recipes && !scanning ? (
        <div className="library-empty">
          <Icon name="book-open" />
          <h2>Your Mealie doesn't have any recipes yet</h2>
          <p className="muted">
            Bring some in from recipe sites you pick, or add them in Mealie. Setting up a few categories and tags first
            means new recipes get sorted as they arrive.
          </p>
          <div className="library-empty-actions">
            <button type="button" className="primary" onClick={() => onNavigate?.("discover")}>
              <Icon name="globe" /> Find recipes in Discover
            </button>
            <button type="button" className="ghost" onClick={() => onNavigate?.("organize")}>
              <Icon name="tag" /> Add starter categories and tags
            </button>
          </div>
        </div>
      ) : (
        <>
          {data?.score ? <ScoreCard score={data.score} /> : null}

          <section className="library-section" aria-labelledby="attention-title">
            <div className="library-attention-head">
              <h3 id="attention-title">Needs attention</h3>
              <KeptRecipes count={Object.keys(data?.kept || {}).length} onError={onError} />
            </div>
            {scanning && findings.length === 0 ? (
              <p className="muted library-quiet">Findings show up here when the scan finishes.</p>
            ) : data?.needs_scan && findings.length === 0 ? (
              <p className="muted library-quiet">Scan again to see what's left after your last changes.</p>
            ) : findings.length === 0 ? (
              <p className="library-quiet library-clear"><Icon name="check-circle" /> Nothing needs attention right now.</p>
            ) : (
              <ul className="finding-list">
                {findings.map((finding) => (
                  <FindingRow
                    key={finding.id}
                    finding={finding}
                    disabled={applying || scanning}
                    onList={() => setMissingList(finding.list)}
                    onAction={() => {
                      const action = finding.action || {};
                      if (action.type === "review") setReview({ runId: action.run_id, groups: action.groups });
                      else if (action.type === "task") jobs.openJob(action.task_id, action.options);
                      else if (action.type === "page") onNavigate?.(action.page);
                    }}
                  />
                ))}
              </ul>
            )}
          </section>
        </>
      )}

      <RecentActivity taskTitle={taskTitle} onOpenTasks={() => onOpenTask?.()} canApplyTask={() => canApplyCleanup} onError={onError} />
      {jobs.sheets}

      {missingList ? <MissingList dimension={missingList} onClose={() => setMissingList("")} /> : null}

      {review ? (
        <FindingReview
          review={review}
          kept={data?.kept}
          canApply={canApplyCleanup}
          onClose={() => setReview(null)}
          onApplied={(run) => {
            setReview(null);
            if (run?.run_id) setApplyRunId(run.run_id);
          }}
          onError={onError}
        />
      ) : null}
    </section>
  );
}

function ScoreCard({ score }) {
  return (
    <section className="library-score" aria-label={`Library score ${score.value} out of 100`}>
      <div className="score-ring" style={{ "--score": score.value }}>
        <span>{score.value}</span>
      </div>
      <div className="score-body">
        <strong>{score.label}</strong>
        <ul className="score-parts">
          {score.parts.map((part) => (
            <li key={part.key}>
              <span>{SCORE_PART_LABELS[part.key] || part.key}</span>
              <span className="score-bar" aria-hidden="true"><span style={{ width: `${part.percent}%` }} /></span>
              <span className="score-pct">{part.percent}%</span>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

function FindingRow({ finding, disabled, onAction, onList }) {
  return (
    <li className={`finding finding-${finding.severity}`}>
      <span className="finding-count" aria-hidden="true">{finding.count}</span>
      <div className="finding-body">
        <strong>{findingTitle(finding)}</strong>
        <span className="muted">
          {finding.examples?.length ? finding.examples.join(" · ") : finding.detail}
        </span>
      </div>
      {finding.action || finding.list ? (
        <div className="finding-actions">
          {finding.list ? (
            <button type="button" className="ghost" onClick={onList}>
              <Icon name="search" />
              {finding.action ? "See which" : "See recipes"}
            </button>
          ) : null}
          {finding.action ? (
            <button type="button" className="ghost" onClick={onAction} disabled={disabled}>
              <Icon name={SEVERITY_ICON[finding.severity] || "info"} />
              {finding.action.label || "Open"}
            </button>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function FindingReview({ review, kept, canApply, onClose, onApplied, onError }) {
  const run = useRun(review.runId);
  const result = useRunResult(run.data);
  const collected = useMemo(
    () => withoutKept(filterCollected(collectItems(result.data?.results), review.groups), kept),
    [result.data, review.groups, kept]
  );
  if (!run.data || !result.data) {
    // Opened from a finding: say it's coming, or why it can't, never nothing.
    const error = run.error || result.error;
    return (
      <Dialog.Root open onOpenChange={(open) => { if (!open) onClose(); }}>
        <Dialog.Portal>
          <Dialog.Overlay className="sheet-overlay" />
          <Dialog.Content className="review-sheet review-sheet-small" aria-describedby={undefined}>
            <header className="review-sheet-head">
              <Dialog.Title className="review-sheet-title">Review the changes</Dialog.Title>
              <Dialog.Close className="ghost small" aria-label="Close"><Icon name="x" /></Dialog.Close>
            </header>
            <div className="review-sheet-body">
              {error ? (
                <LoadError
                  what="this review. Its scan may have been cleared; scan again to see what's left"
                  error={error}
                  onRetry={() => (run.error ? run.refetch() : result.refetch())}
                  retrying={run.isFetching || result.isFetching}
                />
              ) : (
                <p className="muted" role="status">Loading the review…</p>
              )}
            </div>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    );
  }
  return (
    <ReviewSheet
      key={`${review.runId}-${(review.groups || []).join(",")}`}
      open
      onOpenChange={(open) => { if (!open) onClose(); }}
      run={run.data}
      taskTitle="Clean up the recipe list"
      collected={collected}
      reviewable
      canApply={canApply}
      onApplied={onApplied}
      onError={onError}
    />
  );
}

function RecentActivity({ taskTitle, onOpenTasks, canApplyTask, onError }) {
  const [openRun, setOpenRun] = useState(null);
  return (
    <section className="library-section" aria-labelledby="recent-title">
      <div className="library-section-head">
        <h3 id="recent-title">Recent activity</h3>
        <button type="button" className="link-inline" onClick={onOpenTasks}>All tools</button>
      </div>
      <ActivityList taskTitle={taskTitle} onOpen={setOpenRun} limit={5} emptyText="Nothing has run yet. Scans and jobs show up here." />
      <RunSheet
        runId={openRun}
        open={Boolean(openRun)}
        onOpenChange={(open) => { if (!open) setOpenRun(null); }}
        taskTitle={taskTitle}
        canApply={canApplyTask}
        onError={onError}
      />
    </section>
  );
}

function ScanProgress({ steps, onError }) {
  const active = steps.filter((step) => step.status === "running" || step.status === "queued").map((step) => step.run_id);
  return (
    <section className="scan-progress" aria-label="Scan progress" aria-live="polite">
      <div className="scan-progress-top">
        <p className="scan-progress-head">
          <strong>Scanning your library</strong> <span className="muted">{stepHeading(steps)}</span>
        </p>
        <StopRunButton runIds={active} label="Stop scan" what="the scan" onError={onError} />
      </div>
      <ol className="scan-steps">
        {steps.map((step) => {
          const { state, detail, percent } = describeStep(step);
          return (
            <li key={step.task_id} className={`scan-step is-${state}`}>
              <Icon
                name={state === "done" ? "check-circle" : state === "failed" ? "x-circle" : state === "running" ? "loader" : "clock"}
                className={state === "running" ? "spin" : ""}
              />
              <div className="scan-step-body">
                <span className="scan-step-title">{step.title}</span>
                <span className="muted tiny">{detail}</span>
                {percent != null && state === "running" ? (
                  <span className="scan-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
                    <span style={{ width: `${percent}%` }} />
                  </span>
                ) : null}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
