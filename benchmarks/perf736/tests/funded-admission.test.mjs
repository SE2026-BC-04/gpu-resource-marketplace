import test from "node:test";
import assert from "node:assert/strict";
import { fundedAdmissionRequest, fundedJobReadback, matchOwnerJobReadback } from "../funded-admission.mjs";

const intent = "11111111-1111-4111-8111-111111111111";
const job = "22222222-2222-4222-8222-222222222222";
const listing = "33333333-3333-4333-8333-333333333333";
const response = (status = 201, disposition = "ADMITTED") => ({ status,
  body: { admission_disposition: disposition, job: { id: job, listing_id: listing } },
  location: `/api/v1/jobs/${job}` });

test("funded admission has bodyless canonical path and owner Job readback", () => {
  assert.deepEqual(fundedAdmissionRequest(intent), { method: "POST", path: `/api/v1/escrow-intents/${intent}/admit` });
  assert.throws(() => fundedAdmissionRequest("../jobs"));
  const target = fundedJobReadback(response(), listing);
  assert.equal(target.path, `/api/v1/jobs/${job}`);
  assert.equal(matchOwnerJobReadback({ status: 200, body: { id: job, listing_id: listing } }, target), true);
  assert.equal(matchOwnerJobReadback({ status: 403, body: { id: job, listing_id: listing } }, target), false);
  assert.equal(matchOwnerJobReadback({ status: 200, body: { id: job, listing_id: intent } }, target), false);
});

test("rejects 202, incorrect disposition, cross-origin Location and mismatched Listing", () => {
  assert.equal(fundedJobReadback(response(202), listing), null);
  assert.equal(fundedJobReadback(response(200, "ADMITTED"), listing), null);
  assert.equal(fundedJobReadback({ ...response(), location: `https://other/api/v1/jobs/${job}` }, listing), null);
  assert.equal(fundedJobReadback(response(), intent), null);
  assert.equal(fundedJobReadback(response(200, "ALREADY_ADMITTED"), listing).disposition, "ALREADY_ADMITTED");
});
