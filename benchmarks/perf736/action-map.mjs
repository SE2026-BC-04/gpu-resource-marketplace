import { ACTIONS, selectFixtureItem } from "./profile.mjs";

function requireString(value, label) {
  if (typeof value !== "string" || value.length === 0) throw new TypeError(`fixture has no ${label}`);
  return value;
}

function requireItem(items, label, iterationIndex) {
  if (!Array.isArray(items) || items.length === 0) throw new TypeError(`fixture has no ${label}`);
  return selectFixtureItem(items, iterationIndex);
}

/** Map one approved PERF-736 role/action to its existing API request. */
export function mapWorkloadAction(role, actionId, account, { iterationIndex = 0, submitValues } = {}) {
  if (!ACTIONS[role]?.some((action) => action.id === actionId)) {
    throw new TypeError("workload action is not approved for this role");
  }

  switch (actionId) {
    case "browse_listings":
      return { method: "GET", path: "/api/v1/gpu-listings?scope=marketplace&limit=20" };
    case "read_job": {
      const jobId = requireItem(account.job_ids, "owned Client Job", iterationIndex);
      return { method: "GET", path: `/api/v1/jobs/${requireString(jobId, "owned Client Job")}` };
    }
    case "read_signed_result": {
      const jobId = requireItem(account.signed_result_job_ids, "accepted Signed Result Job", iterationIndex);
      return {
        method: "GET",
        path: `/api/v1/jobs/${requireString(jobId, "accepted Signed Result Job")}/signed-result`,
      };
    }
    case "submit_job": {
      const listing = requireItem(account.submit_listings, "submission Listing", iterationIndex);
      const listingId = requireString(listing?.listing_id, "submission Listing");
      if (
        !submitValues
        || ![1, 2, 4].includes(submitValues.gpu_count)
        || ![2, 5, 10].includes(submitValues.duration_seconds)
      ) {
        throw new TypeError("approved bounded Job submission values are required");
      }
      return {
        method: "POST",
        path: "/api/v1/jobs",
        body: {
          listing_id: listingId,
          gpu_count: submitValues.gpu_count,
          duration_seconds: submitValues.duration_seconds,
        },
      };
    }
    case "read_owned_listings":
      return { method: "GET", path: "/api/v1/gpu-listings?scope=mine&limit=20" };
    case "read_assigned_jobs":
      return { method: "GET", path: "/api/v1/jobs?scope=assigned&limit=20" };
    case "read_reputation":
      return {
        method: "GET",
        path: `/api/v1/workers/${requireString(account.worker_id, "Worker identity")}/reputation`,
      };
    case "edit_mock_price": {
      const listing = requireItem(account.reserved_price_listings, "reserved Worker price-edit Listing", iterationIndex);
      return {
        method: "PATCH",
        path: `/api/v1/gpu-listings/${requireString(listing?.listing_id, "reserved Worker price-edit Listing")}`,
        body: { mock_price_per_hour: requireString(listing?.next_price, "reserved Worker mock price") },
      };
    }
    case "read_dashboard":
      return { method: "GET", path: "/api/v1/dashboard/admin" };
    case "read_all_jobs":
      return { method: "GET", path: "/api/v1/jobs?scope=all&limit=20" };
    case "review_dispute_or_reputation": {
      const target = requireItem(account.review_targets, "Admin dispute/reputation review target", iterationIndex);
      if (target?.kind === "dispute") {
        return {
          method: "GET",
          path: `/api/v1/jobs/${requireString(target.job_id, "Admin dispute Job target")}/dispute`,
        };
      }
      if (target?.kind === "reputation") {
        return {
          method: "GET",
          path: `/api/v1/workers/${requireString(target.worker_id, "Admin reputation Worker target")}/reputation`,
        };
      }
      throw new TypeError("Admin review target must be a documented dispute or reputation read");
    }
    default:
      throw new TypeError("workload action has no API request mapping");
  }
}
