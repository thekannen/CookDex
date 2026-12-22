import assert from "node:assert/strict";
import { createServer } from "vite";

const server = await createServer({
  root: process.cwd(),
  appType: "custom",
  logLevel: "error",
  optimizeDeps: {
    entries: [],
    noDiscovery: true,
  },
  server: { middlewareMode: true },
});

const failures = [];

globalThis.window = {
  location: {
    pathname: "/",
  },
};

function check(name, fn) {
  try {
    fn();
    console.log(`PASS ${name}`);
  } catch (error) {
    failures.push({ name, error });
    console.error(`FAIL ${name}`);
    console.error(error.message);
  }
}

try {
  const utils = await server.ssrLoadModule("/src/utils.jsx");
  const scheduleFields = await server.ssrLoadModule("/src/pages/tasks/scheduleFields.js");

  const originalNow = Date.now;
  Date.now = () => new Date("2026-05-02T12:00:00.000Z").getTime();
  try {
    check("date helpers keep compact relative labels and ignore invalid input", () => {
      assert.equal(utils.formatRelativeTime("2026-05-02T11:55:00.000Z"), "5m ago");
      assert.equal(utils.formatRelativeTime("2026-05-02T10:00:00.000Z"), "2h ago");
      assert.equal(utils.formatRelativeTime("2026-04-30T12:00:00.000Z"), "2d ago");
      assert.equal(utils.formatRelativeTime("2026-04-11T12:00:00.000Z"), "3w ago");
      assert.equal(utils.formatRelativeTime("2026-04-30T13:00:00.000Z"), "1d ago");
      assert.equal(utils.formatRelativeTime("not-a-date"), "");
    });

    check("countdown and runtime helpers preserve existing labels and ignore invalid input", () => {
      assert.equal(utils.formatCountdown("2026-05-02T12:30:00.000Z"), "in 30m");
      assert.equal(utils.formatCountdown("2026-05-02T14:05:00.000Z"), "in 2h 5m");
      assert.equal(utils.formatCountdown("2026-05-04T12:00:00.000Z"), "in 2d");
      assert.equal(utils.formatCountdown("2026-05-02T11:59:00.000Z"), "overdue");
      assert.equal(utils.formatCountdown("not-a-date"), null);
      assert.equal(
        utils.formatRunTime({ started_at: "2026-05-02T11:59:50.000Z", status: "running" }),
        "00:00:10"
      );
    });
  } finally {
    Date.now = originalNow;
  }

  check("task datetime helpers preserve local datetime input behavior", () => {
    const localInput = "2026-05-02T08:30";
    assert.equal(scheduleFields.toDateTimeLocalValue(localInput), localInput);
    assert.equal(scheduleFields.localDatetimeToUTC(localInput), new Date(localInput).toISOString());
    assert.equal(scheduleFields.localDatetimeToUTC("not-a-date"), "not-a-date");
  });
} finally {
  await server.close();
}

if (failures.length > 0) {
  console.error(`\n${failures.length} verification check(s) failed.`);
  process.exit(1);
}

console.log("\nAll utility verification checks passed.");
