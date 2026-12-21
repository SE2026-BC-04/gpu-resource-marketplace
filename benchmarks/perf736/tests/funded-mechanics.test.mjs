import test from "node:test";
import assert from "node:assert/strict";
import { childRequestId, runFundedJourney } from "../funded-journey.mjs";
import { analyzeFundedAdmissions } from "../funded-analysis.mjs";

test("multi-request journey uses distinct child IDs and one think interval", () => {
  const events = [], sleeps = [];
  const result = runFundedJourney({ rootId: "perf736-SCA-1X-1-1-0", steps: ["intent", "quote", "admit"].map(name => ({ name, accept: r => r.status === 200 })),
    request: () => ({ status: 200 }), record: e => events.push(e), sleep: s => sleeps.push(s) });
  assert.equal(result.status, "STEPS_COMPLETED");
  assert.equal(new Set(events.filter(e => e.type === "response").map(e => e.request_id)).size, 3);
  assert.equal(events.filter(e => e.type === "action_completed").length, 1);
  assert.deepEqual(sleeps, [5]);
  assert.throws(() => childRequestId("bad", 0));
});

test("failed and thrown steps are retained and stop subsequent requests", () => {
  for (const throws of [false, true]) {
    const events = [], sleeps = [];
    const call = () => runFundedJourney({ rootId: "perf736-a", steps: [{ name: "first", accept: r => r.status === 200 }, { name: "later", accept: () => true }],
      request: () => { if (throws) throw new Error("transport"); return { status: 503 }; },
      record: e => events.push(e), sleep: s => sleeps.push(s) });
    if (throws) assert.throws(call, /transport/); else assert.equal(call().status, "FAILED_STEP");
    assert.equal(events.filter(e => e.type === "request_started").length, 1);
    assert.equal(events.filter(e => e.type === (throws ? "request_failed" : "response")).length, 1);
    assert.deepEqual(sleeps, [5]);
  }
});

function evidence(count) {
  const responses = [], serverSamples = [], outcomes = [];
  for (let i = 0; i < count; i++) {
    const request_id = `r${i}`;
    responses.push({ request_id, status: 201 });
    serverSamples.push({ request_id, status: 201, operation: "submit", timestamp_ms: 1000, duration_ms: i });
    outcomes.push({ request_id, disposition: "ADMITTED", committed: true, authoritative_readback: true,
      funding_finalized: true, currentness_verified: true, job_id: `j${i}`, intent_id: `i${i}`, quote_id: `q${i}`,
      listing_version: "1", price_version: "1", payer_binding: "p", provider_binding: "w", payee_binding: "e" });
  }
  return { responses, serverSamples, outcomes, startMs: 0, endMs: 2000 };
}

test("only newly committed authoritative admissions contribute server p95 and 500-sample boundary", () => {
  let input = evidence(500), result = analyzeFundedAdmissions(input);
  assert.equal(result.provisional_candidates, 500);
  assert.equal(result.accepted_samples, 0);
  assert.equal(result.server_p95_ms, null);
  assert.equal(result.sample_count_sufficient, false);
  input.outcomes[0].disposition = "REPLAYED";
  input.responses[1].status = input.serverSamples[1].status = 202;
  input.outcomes[2].authoritative_readback = false;
  result = analyzeFundedAdmissions(input);
  assert.equal(result.provisional_candidates, 497);
  assert.equal(result.accepted_samples, 0);
  assert.equal(result.sample_count_sufficient, false);
  assert.equal(result.verdict, "BLOCKED_PENDING_INTEGRATED_EVIDENCE");
});

test("missing timing, duplicate request or duplicate accepted identity fails closed", () => {
  const missing = evidence(1); missing.serverSamples = [];
  assert.throws(() => analyzeFundedAdmissions(missing), /matching response/);
  const duplicate = evidence(2); duplicate.responses.push(duplicate.responses[0]);
  assert.throws(() => analyzeFundedAdmissions(duplicate), /duplicate/);
  const reused = evidence(2); reused.outcomes[1].job_id = reused.outcomes[0].job_id;
  assert.throws(() => analyzeFundedAdmissions(reused), /duplicate admitted/);
});

test("HTTP 200 is a replay and missing outcome is reported, never an accepted sample", () => {
  const input = evidence(3);
  input.responses[0].status = input.serverSamples[0].status = 200;
  input.outcomes[0].disposition = "ALREADY_ADMITTED";
  input.responses[1].status = input.serverSamples[1].status = 200;
  input.outcomes.pop();
  const result = analyzeFundedAdmissions(input);
  assert.equal(result.accepted_samples, 0);
  assert.deepEqual(result.classifications.map(x => x.classification), ["REPLAYED", "UNCONFIRMED", "MISSING_OUTCOME"]);
});
