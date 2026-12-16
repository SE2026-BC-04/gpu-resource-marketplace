import { PROFILE } from "./profile.mjs";
import { validateFixturePlan } from "./fixture-plan.mjs";
import { validateFixtureAttestation } from "./fixture-provenance.mjs";

function requireToken(actorAccounts, role, userId) {
  const entry = actorAccounts?.[role]?.find((item) => item.profile_id === userId);
  if (!entry || typeof entry.access_token !== "string" || entry.access_token.length < 32) {
    throw new TypeError(`missing pre-authenticated ${role} token for planned test identity`);
  }
  return entry.access_token;
}

function requireReviewTargets(actor) {
  if (!Array.isArray(actor.review_targets) || actor.review_targets.length === 0 || actor.review_targets.some((target) =>
    (target?.kind === "dispute" && !/^[0-9a-f-]{36}$/i.test(target.job_id || "")) ||
    (target?.kind === "reputation" && !/^[0-9a-f-]{36}$/i.test(target.worker_id || "")) ||
    !["dispute", "reputation"].includes(target?.kind)
  )) throw new TypeError("Admin token inventory must name documented seeded dispute or reputation read targets");
  return actor.review_targets;
}

export function buildAccountsManifest(plan, actors, fixtureSha, provenance) {
  if (!/^[0-9a-f]{64}$/.test(fixtureSha || "")) throw new TypeError("fixture snapshot hash must be SHA-256");
  if (plan?.schema !== "perf736.fixture-plan.v1" || actors?.schema !== "perf736.actor-tokens.v1" || actors.source_revision !== plan.source_revision) {
    throw new TypeError("fixture plan and actor-token inventory do not match");
  }
  validateFixturePlan(plan);
  if (
    actors.fixture_plan_sha256 !== plan.plan_sha256 ||
    actors.fixture_sha256 !== fixtureSha ||
    actors.fixture_discard_required !== false ||
    actors.workload_mutation_smoke !== null ||
    !Array.isArray(actors.api_replica_urls)
  ) throw new TypeError("actor-token inventory is stale, mutated, or not bound to the exact fixture");
  validateFixtureAttestation(provenance?.attestation, {
    planSha256: plan.plan_sha256,
    fixtureSha256: fixtureSha,
    attestationSha256: provenance?.attestationSha256,
    dirtyMarkerExists: provenance?.dirtyMarkerExists,
    replicaUrls: actors.api_replica_urls,
  });
  if (
    actors.fixture_attestation_sha256 !== provenance.attestationSha256 ||
    actors.fixture_attestation_id !== provenance.attestation.attestation_id
  ) throw new TypeError("actor-token inventory does not match the current launch attestation");
  for (const role of Object.keys(PROFILE.roles)) {
    const planned = role === "CLIENT" ? plan.client_accounts : role === "WORKER" ? plan.workers.filter((worker) => worker.active_test_worker) : plan.admin_accounts;
    const supplied = actors.accounts?.[role];
    if (!Array.isArray(planned) || !Array.isArray(supplied) || supplied.length !== planned.length) {
      throw new TypeError(`planned ${role} identities and actor-token inventory count differ`);
    }
    const ids = new Set();
    for (const actor of supplied) {
      if (typeof actor.profile_id !== "string" || ids.has(actor.profile_id)) throw new TypeError(`duplicate or invalid ${role} profile identity`);
      ids.add(actor.profile_id);
    }
    const expectedIds = new Set(planned.map((item) => role === "WORKER" ? item.user_id : item.user_id));
    if (ids.size !== expectedIds.size || [...ids].some((id) => !expectedIds.has(id))) throw new TypeError(`${role} actor identities do not match fixture plan`);
  }

  const clientJobs = new Map(plan.client_accounts.map((account) => [account.user_id, []]));
  const clientResultJobs = new Map(plan.client_accounts.map((account) => [account.user_id, []]));
  for (const job of plan.terminal_jobs) {
    clientJobs.get(job.client_id)?.push(job.id);
    clientResultJobs.get(job.client_id)?.push(job.id);
  }
  for (const job of plan.queued_jobs) clientJobs.get(job.client_id)?.push(job.id);

  const workerListings = new Map(plan.workers.map((worker) => [worker.id, []]));
  for (const listing of plan.listings) workerListings.get(listing.worker_id)?.push(listing);
  const workerJobs = new Map(plan.workers.map((worker) => [worker.id, []]));
  for (const job of [...plan.terminal_jobs, ...plan.queued_jobs]) workerJobs.get(job.worker_id)?.push(job.id);
  const activeWorkers = plan.workers.filter((worker) => worker.active_test_worker);
  const adminActors = new Map(actors.accounts.ADMIN.map((actor) => [actor.profile_id, actor]));

  return {
    schema: "perf736.accounts.v1",
    dataset: plan.dataset,
    profile: plan.profile,
    seed: plan.seed,
    source_revision: plan.source_revision,
    fixture_epoch_utc: plan.fixture_epoch_utc,
    fixture_plan_sha256: plan.plan_sha256,
    fixture_sha256: fixtureSha,
    fixture_attestation_sha256: provenance.attestationSha256,
    fixture_attestation_id: provenance.attestation.attestation_id,
    accounts: {
      CLIENT: plan.client_accounts.map((account) => ({
        profile_id: account.user_id,
        access_token: requireToken(actors.accounts, "CLIENT", account.user_id),
        job_ids: clientJobs.get(account.user_id),
        signed_result_job_ids: clientResultJobs.get(account.user_id),
        submit_listings: activeWorkers.map((worker) => ({ listing_id: workerListings.get(worker.id)[0].id })),
      })),
      WORKER: activeWorkers.map((worker) => ({
        profile_id: worker.user_id,
        access_token: requireToken(actors.accounts, "WORKER", worker.user_id),
        worker_id: worker.id,
        assigned_job_ids: workerJobs.get(worker.id),
        reserved_price_listings: workerListings.get(worker.id)
          .filter((listing) => listing.reserved_for_worker_price_edit)
          .map((listing) => ({ listing_id: listing.id, next_price: listing.worker_price_edit_value })),
      })),
      ADMIN: plan.admin_accounts.map((account) => ({
        profile_id: account.user_id,
        access_token: requireToken(actors.accounts, "ADMIN", account.user_id),
        review_targets: requireReviewTargets(adminActors.get(account.user_id)),
      })),
    },
  };
}
