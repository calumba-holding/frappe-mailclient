import { isDeepStrictEqual } from "node:util";
const { recheckedSeal } = await import(process.argv[2]);

const max = Number.MAX_SAFE_INTEGER;
const save = {
  draftId: "draft", threadId: "thread", revision: 12, savedRevision: 11,
  payloadSha256: "hash", sealedBy: "sender",
};
const saved = {
  name: save.draftId, draft_state: "editing", draft_revision: 11, payload_sha256: "hash",
  sealed_by: null, sealed_sha256: null, send_after: null, supports_send_revision: true,
};
const queued = {
  ...saved, draft_state: "queued_undo", draft_revision: 12, sealed_sha256: "hash",
  sealed_by: "sender", send_after: "1970-01-01 00:01:00",
};
const states = ["editing", "proposed"];
const malformed = [0, -1, 1.5, max + 1, NaN, Infinity, null, undefined, "11"];
const run = (draft, changes) => recheckedSeal(draft, { ...save, ...changes }, 1000);
const stale = (draft, changes) => run(draft, changes).type === "stale";
const probes = [
  () => states.every(draft_state => [1, 11, max - 1].every(savedRevision =>
    run({ ...saved, draft_state, draft_revision: savedRevision }, { savedRevision, revision: savedRevision + 1 }).type === "sealFailed")),
  () => states.every(draft_state => ["other", "", undefined].every(name =>
    stale({ ...saved, name, draft_state }))),
  () => [1, 10, 11, 13, max].every(revision => stale(saved, { revision })),
  () => malformed.every(value =>
    stale(saved, { revision: value }) &&
    stale({ ...saved, draft_revision: value }, { savedRevision: value, revision: Number(value) + 1 })) &&
    stale({ ...saved, draft_revision: max }, { savedRevision: max, revision: max + 1 }),
  () => stale(undefined) && stale({ ...saved, draft_revision: 12 }) &&
    ["sent", "discarded", "stale", "unknown"].every(draft_state => stale({ ...saved, draft_state })),
  () => [11, null].every(savedRevision => isDeepStrictEqual(
    run(queued, { savedRevision }), { type: "sealed", draftId: "draft", revision: 12, deadline: 60000 })),
  () => [{ name: "other" }, { sealed_by: "other" }, { sealed_sha256: "other" },
    { draft_revision: 14 }, { supports_send_revision: false }].every(delta => stale({ ...queued, ...delta })),
];
if (process.argv[3] === "--post-hoc") {
  const { payload_sha256, send_after, supports_send_revision, ...original } = saved;
  process.stdout.write(JSON.stringify({
    missing_payload_stopped: stale(original),
    invalid_deadline_sealed: run({ ...queued, send_after: "invalid" }).type === "sealed",
  }));
} else {
  process.stdout.write(JSON.stringify(probes.map(check => {
    try { return Number(check()); } catch { return 0; }
  })));
}
