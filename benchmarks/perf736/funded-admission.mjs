// Route mapping follows TV5's scoped HTTP handoff; this does not establish
// chain finality or replace the independent committed-intent oracle.
const UUID4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

export function fundedAdmissionRequest(intentId) {
  if (typeof intentId !== "string" || !UUID4.test(intentId)) throw new TypeError("invalid intent identity");
  return { method: "POST", path: `/api/v1/escrow-intents/${intentId}/admit` };
}

export function fundedJobReadback(response, expectedListingId) {
  if (!response || ![200, 201].includes(response.status) ||
      !response.body || typeof response.body !== "object" ||
      !UUID4.test(response.body.job?.id || "") || !UUID4.test(expectedListingId || "") ||
      response.body.job.listing_id !== expectedListingId ||
      response.location !== `/api/v1/jobs/${response.body.job.id}`) return null;
  const disposition = response.body.admission_disposition;
  if ((response.status === 201 && disposition !== "ADMITTED") ||
      (response.status === 200 && disposition !== "ALREADY_ADMITTED")) return null;
  return { method: "GET", path: response.location, job_id: response.body.job.id,
    listing_id: expectedListingId, disposition };
}

export function matchOwnerJobReadback(readback, expected) {
  return !!readback && readback.status === 200 && !!expected &&
    readback.body?.id === expected.job_id && readback.body?.listing_id === expected.listing_id;
}
