// Admission samples must be joined to independently produced authoritative
// committed readback. This function alone cannot certify a benchmark run.
export function analyzeFundedAdmissions({ responses, serverSamples, outcomes, startMs, endMs }) {
  if (![responses, serverSamples, outcomes].every(Array.isArray) ||
      !Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) {
    throw new TypeError("invalid funded evidence or plateau window");
  }
  const unique = (rows, key, label) => {
    const map = new Map();
    for (const row of rows) {
      if (!row || typeof row[key] !== "string" || !row[key] || map.has(row[key])) {
        throw new TypeError(`missing or duplicate ${label}`);
      }
      map.set(row[key], row);
    }
    return map;
  };
  const responseById = unique(responses, "request_id", "response request ID");
  const timingById = unique(serverSamples, "request_id", "server request ID");
  const outcomeById = unique(outcomes, "request_id", "outcome request ID");
  const accepted = [], classifications = [], jobIds = new Set(), intentIds = new Set();
  for (const [id, outcome] of outcomeById) {
    const response = responseById.get(id), timing = timingById.get(id);
    if (!response || !timing || response.status !== timing.status || timing.operation !== "submit" ||
        !Number.isFinite(timing.timestamp_ms) || !Number.isFinite(timing.duration_ms) || timing.duration_ms < 0) {
      throw new TypeError("admission outcome lacks matching response and server timing");
    }
    let classification = "UNCONFIRMED";
    const identity = [outcome.job_id, outcome.intent_id, outcome.quote_id, outcome.listing_version,
      outcome.price_version, outcome.payer_binding, outcome.provider_binding, outcome.payee_binding];
    if (["REPLAYED", "ALREADY_ADMITTED"].includes(outcome.disposition)) classification = "REPLAYED";
    else if (response.status === 201 && outcome.disposition === "ADMITTED" &&
      outcome.committed === true && outcome.authoritative_readback === true && outcome.funding_finalized === true &&
      outcome.currentness_verified === true && identity.every((v) => typeof v === "string" && v.length > 0)) {
      if (jobIds.has(outcome.job_id) || intentIds.has(outcome.intent_id)) throw new TypeError("duplicate admitted Job or Intent");
      jobIds.add(outcome.job_id); intentIds.add(outcome.intent_id);
      classification = "PROVISIONAL_CANDIDATE";
      if (timing.timestamp_ms >= startMs && timing.timestamp_ms < endMs) accepted.push(timing.duration_ms);
    }
    classifications.push({ request_id: id, classification });
  }
  for (const [id] of responseById) {
    if (!outcomeById.has(id)) classifications.push({ request_id: id, classification: "MISSING_OUTCOME" });
  }
  accepted.sort((a, b) => a - b);
  // The supplied fields are not an authoritative oracle. Do not publish a
  // qualifying sample count or p95 until the independently verified producer
  // contract and integrated evidence are available.
  return { classifications, provisional_candidates: accepted.length,
    accepted_samples: 0, server_p95_ms: null,
    sample_count_sufficient: false, verdict: "BLOCKED_PENDING_INTEGRATED_EVIDENCE" };
}
