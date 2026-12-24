// Shared mechanics for a funded journey. Route specifications and the
// authoritative disposition/readback adapter must come from the integrated SUT.
export function childRequestId(rootId, ordinal) {
  if (typeof rootId !== "string" || !/^perf736-[A-Za-z0-9-]+$/.test(rootId) ||
      !Number.isSafeInteger(ordinal) || ordinal < 0) throw new TypeError("invalid journey identity");
  return `${rootId}-r${ordinal}`;
}

export function runFundedJourney({ rootId, steps, request, record, sleep, thinkSeconds = 5 }) {
  if (!Array.isArray(steps) || !steps.length || typeof request !== "function" ||
      typeof record !== "function" || typeof sleep !== "function" || thinkSeconds !== 5) {
    throw new TypeError("funded journey requires explicit steps, callbacks and approved think time");
  }
  let completed = false;
  const responses = [];
  record({ type: "action_selected", root_id: rootId });
  try {
    for (let index = 0; index < steps.length; index++) {
      const step = steps[index];
      if (!step || typeof step.name !== "string" || typeof step.accept !== "function") {
        throw new TypeError("each funded step requires a name and acceptance predicate");
      }
      const requestId = childRequestId(rootId, index);
      record({ type: "request_started", root_id: rootId, request_id: requestId, step: step.name });
      let response;
      try {
        response = request(step, requestId, responses);
      } catch (error) {
        record({ type: "request_failed", root_id: rootId, request_id: requestId, step: step.name });
        throw error;
      }
      responses.push(response);
      record({ type: "response", root_id: rootId, request_id: requestId, step: step.name, status: response.status });
      if (!step.accept(response)) return { status: "FAILED_STEP", step: step.name, responses };
    }
    completed = true;
    return { status: "STEPS_COMPLETED", responses };
  } finally {
    record({ type: "action_completed", root_id: rootId, steps_completed: completed });
    sleep(thinkSeconds);
  }
}
