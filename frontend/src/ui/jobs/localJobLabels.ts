import type { JobResponse } from "../../api/jobs";
import { config } from "../../config";
import { demoJobTitles } from "./demoJobTitles";

const STORAGE_PREFIX = "gpm.local-demo.job-label.v1:";
const JOB_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const MAX_NAME_CODEPOINTS = 80;

export function demoJobNamesEnabled(): boolean {
  return config.localDemoAccountsEnabled || config.walletPaymentTestEnabled;
}

export function getJobDisplayTitle(job: Pick<JobResponse, "id" | "gpu_count" | "duration_seconds">): string | null {
  const savedName = getLocalJobName(job.id);
  if (savedName || !demoJobNamesEnabled()) return savedName;
  return demoJobTitles[job.id] ?? `Thuê ${job.gpu_count} GPU · ${job.duration_seconds} giây`;
}

function storageKey(jobId: string): string {
  return `${STORAGE_PREFIX}${jobId}`;
}

/** Store a non-authoritative label for this demo browser; never send it to the Job API. */
export function setLocalJobName(jobId: string, rawName: string): void {
  if (typeof window === "undefined" || !JOB_ID.test(jobId)) return;
  const name = Array.from(rawName.trim()).slice(0, MAX_NAME_CODEPOINTS).join("");
  try {
    if (name) window.localStorage.setItem(storageKey(jobId), name);
    else window.localStorage.removeItem(storageKey(jobId));
  } catch {
    // A private browsing policy may disable local storage; Job submission remains unaffected.
  }
}

export function getLocalJobName(jobId: string): string | null {
  if (typeof window === "undefined" || !JOB_ID.test(jobId)) return null;
  try {
    const name = window.localStorage.getItem(storageKey(jobId));
    return name?.trim() || null;
  } catch {
    return null;
  }
}
