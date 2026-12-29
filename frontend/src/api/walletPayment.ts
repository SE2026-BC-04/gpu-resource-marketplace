import { createWalletAdapter, WalletAdapterError } from "./wallet";
import type { Eip1193Provider } from "./wallet";
import type { AuthorizedFetch } from "./authorizedFetch";
import type { JobResponse, JobStatus } from "./jobs";
import { config } from "../config";

const ANVIL_LOCAL_CHAIN_ID = "0x7a69";
const ANVIL_LOCAL_RPC_URL = "http://127.0.0.1:28545";

interface LocalProvider extends Eip1193Provider {
  on?(event: "chainChanged", listener: (chain: unknown) => void): void;
  removeListener?(event: "chainChanged", listener: (chain: unknown) => void): void;
}

// Keep the same extension for linking, switching, claiming and paying during this page session.
let localProvider: LocalProvider | undefined;
export function getLocalWalletProvider(): LocalProvider | undefined {
  if (localProvider) return localProvider;
  const discover = (event: Event) => {
    const detail: unknown = (event as CustomEvent).detail;
    if (isObject(detail) && isObject(detail.info) && detail.info.rdns === "io.metamask"
      && isObject(detail.provider) && typeof detail.provider.request === "function") {
      localProvider ??= detail.provider as unknown as LocalProvider;
    }
  };
  window.addEventListener("eip6963:announceProvider", discover);
  try {
    window.dispatchEvent(new Event("eip6963:requestProvider"));
  } finally {
    window.removeEventListener("eip6963:announceProvider", discover);
  }
  localProvider ??= (window as Window & { ethereum?: LocalProvider }).ethereum;
  return localProvider;
}

export function observeWalletChain(provider: LocalProvider, update: (chain: unknown) => void) {
  let generation = 0;
  const changed = (chain: unknown) => {
    generation++;
    update(chain);
  };
  const refresh = async () => {
    const read = ++generation;
    const chain = await provider.request({ method: "eth_chainId" }).catch(() => null);
    if (generation === read) update(chain);
  };
  if (provider.removeListener) provider.on?.("chainChanged", changed);
  window.addEventListener("focus", refresh);
  void refresh();
  return () => {
    generation++;
    provider.removeListener?.("chainChanged", changed);
    window.removeEventListener("focus", refresh);
  };
}

function isLoopbackPage(): boolean {
  return window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost";
}

export function isAnvilLocalChain(value: unknown): boolean {
  return typeof value === "string" && value.toLowerCase() === ANVIL_LOCAL_CHAIN_ID;
}

export async function switchToAnvilLocal(provider: Eip1193Provider): Promise<void> {
  const onAnvil = async () => isAnvilLocalChain(await ask(provider, "eth_chainId"));
  const requestSwitch = () => provider.request({
    method: "wallet_switchEthereumChain", params: [{ chainId: ANVIL_LOCAL_CHAIN_ID }],
  });
  if (await onAnvil()) return;
  try {
    try {
      await requestSwitch();
    } catch (error) {
      if (!isObject(error) || error.code !== 4902) throw error;
      // Some wallets report an unknown network even when the site has already switched.
      if (await onAnvil()) return;
      if (!isLoopbackPage()) {
        throw new WalletPaymentError("Mở Foxism trên localhost để thêm mạng Anvil local.");
      }
      await provider.request({
        method: "wallet_addEthereumChain",
        params: [{
          chainId: ANVIL_LOCAL_CHAIN_ID,
          chainName: "Anvil local",
          nativeCurrency: { name: "Ether", symbol: "ETH", decimals: 18 },
          rpcUrls: [ANVIL_LOCAL_RPC_URL],
        }],
      });
      if (await onAnvil()) return;
      await requestSwitch();
    }
  } catch (error) {
    if (error instanceof WalletPaymentError) throw error;
    if (isObject(error) && error.code === 4001) {
      throw new WalletPaymentError("Bạn đã hủy yêu cầu thêm hoặc chuyển mạng.");
    }
    if (isObject(error) && error.code === -32002) {
      throw new WalletPaymentError("MetaMask đang có yêu cầu chờ. Mở ví để xác nhận.");
    }
    throw new WalletPaymentError(`Không đổi được mạng. Trong MetaMask, chọn hoặc thêm Anvil local (31337) với RPC ${ANVIL_LOCAL_RPC_URL} và ký hiệu ETH.`);
  }
  if (!await onAnvil()) {
    throw new WalletPaymentError("Ví chưa báo đã chuyển sang Anvil local. Kiểm tra mạng trong MetaMask.");
  }
}
export interface WalletPaymentQuote {
  chain_id: number;
  payer: string;
  token_contract: string;
  escrow_contract: string;
  amount_base_units: string;
  escrow_id: string;
  provider_ref: string;
  provider_version: number;
  payee: string;
  expires_at: number;
  fund_calldata: string;
}

export type WalletPaymentStage = "wallet" | "approval" | "funding" | "confirmation" | "recording";
export type WalletPaymentProgress = (stage: WalletPaymentStage) => void;

export interface WalletPaymentResult {
  approvalTransactionHash?: string;
  fundTransactionHash: string;
  escrowId: string;
  amountBaseUnits: string;
  payee: string;
  job: JobResponse;
}

export interface WalletFaucetResult {
  recipient: string;
  amountBaseUnits: string;
  claimId: string;
  alreadyClaimed: boolean;
}

export interface WalletPaymentStatus {
  job_id: string;
  escrow_id: string;
  escrow_state: "BOUND" | "PAID" | "REFUNDED";
  amount_base_units: string;
  payer: string;
  payee: string;
}

export class WalletPaymentError extends Error {
  constructor(message: string, public readonly outcomeUnknown = false) {
    super(message);
    this.name = "WalletPaymentError";
  }
}

export class WalletAnvilNetworkError extends WalletPaymentError {}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function exactKeys(value: Record<string, unknown>, expected: readonly string[]): boolean {
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  return actual.length === wanted.length && actual.every((key, index) => key === wanted[index]);
}

function validAddress(value: unknown): value is string {
  return typeof value === "string" && /^0x[0-9a-fA-F]{40}$/.test(value);
}

function validBytes32(value: unknown): value is string {
  return typeof value === "string" && /^0x[0-9a-fA-F]{64}$/.test(value);
}

function parseQuote(value: unknown): WalletPaymentQuote {
  const keys = [
    "chain_id", "payer", "token_contract", "escrow_contract", "amount_base_units", "escrow_id", "provider_ref",
    "provider_version", "payee", "expires_at", "fund_calldata",
  ] as const;
  if (!isObject(value) || !exactKeys(value, keys)
    || value.chain_id !== 31337
    || !validAddress(value.payer)
    || !validAddress(value.token_contract)
    || !validAddress(value.escrow_contract)
    || typeof value.amount_base_units !== "string" || !/^[1-9][0-9]*$/.test(value.amount_base_units)
    || !validBytes32(value.escrow_id)
    || !validBytes32(value.provider_ref)
    || !Number.isSafeInteger(value.provider_version) || Number(value.provider_version) < 1
    || !validAddress(value.payee)
    || !Number.isSafeInteger(value.expires_at) || Number(value.expires_at) < 1
    || typeof value.fund_calldata !== "string" || !/^0x[0-9a-fA-F]+$/.test(value.fund_calldata)) {
    throw new WalletPaymentError("The local payment quote was invalid. No transaction was sent.");
  }
  return value as unknown as WalletPaymentQuote;
}

export async function claimLocalTokens(options: {
  provider: Eip1193Provider;
  send: AuthorizedFetch;
}): Promise<WalletFaucetResult> {
  const { provider, send } = options;
  const adapter = createWalletAdapter({ provider, send });
  const address = await requestLocalWalletAccount(provider);
  if (!validAddress(address) || !isAnvilLocalChain(await ask(provider, "eth_chainId"))) {
    throw new WalletPaymentError("Kết nối ví với mạng Anvil local (31337) trước khi nhận FXTC demo.");
  }
  const binding = await adapter.currentBinding();
  if (!binding || binding.chain_id !== 31337 || binding.address.toLowerCase() !== address.toLowerCase()) {
    throw new WalletPaymentError("Ví hiện tại chưa được liên kết với tài khoản Client.");
  }
  let response: Response;
  try {
    response = await send("/api/test-profile/wallet-payment/faucet", { method: "POST", headers: { Accept: "application/json" } });
  } catch {
    throw new WalletPaymentError("Không xác nhận được yêu cầu nhận FXTC local.");
  }
  if (!response.ok) {
    const problem: unknown = await response.json().catch(() => null);
    const detail = isObject(problem) ? problem.detail : undefined;
    if (response.status === 503 && detail === "The disposable Anvil profile is unavailable") {
      throw new WalletPaymentError("Chưa kết nối được với bản triển khai Anvil local. Kiểm tra node và các hợp đồng FXTC.");
    }
    if (response.status === 429) {
      throw new WalletPaymentError("Faucet đã đạt hạn mức. Vui lòng thử lại sau.");
    }
    if (response.status === 409 && detail === "An active local wallet binding is required") {
      throw new WalletPaymentError("Hãy xác minh lại ví local trước khi nhận FXTC.");
    }
    throw new WalletPaymentError("Chưa nhận được FXTC từ faucet local. Kiểm tra số dư ví trước khi thử lại.");
  }
  let raw: unknown;
  try { raw = await response.json(); } catch {
    throw new WalletPaymentError("Phản hồi Faucet local không hợp lệ.");
  }
  if (!isObject(raw) || !exactKeys(raw, ["chain_id", "recipient", "amount_base_units", "claim_id", "already_claimed"])
    || raw.chain_id !== 31337 || !validAddress(raw.recipient) || raw.recipient.toLowerCase() !== address.toLowerCase()
    || typeof raw.amount_base_units !== "string" || !/^[1-9][0-9]*$/.test(raw.amount_base_units)
    || !validBytes32(raw.claim_id) || typeof raw.already_claimed !== "boolean") {
    throw new WalletPaymentError("Phản hồi Faucet local không hợp lệ.");
  }
  return {
    recipient: raw.recipient,
    amountBaseUnits: raw.amount_base_units,
    claimId: raw.claim_id,
    alreadyClaimed: raw.already_claimed,
  };
}

function parsePaidJob(value: unknown): JobResponse {
  const statuses: readonly JobStatus[] = ["QUEUED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"];
  if (!isObject(value) || typeof value.id !== "string" || !/^([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$/.test(value.id)
    || typeof value.listing_id !== "string" || typeof value.worker_id !== "string"
    || typeof value.gpu_count !== "number" || !Number.isInteger(value.gpu_count) || value.gpu_count < 1
    || typeof value.duration_seconds !== "number" || !Number.isInteger(value.duration_seconds) || value.duration_seconds < 1
    || typeof value.status !== "string" || !statuses.includes(value.status as JobStatus)
    || !(value.failure_reason === null || typeof value.failure_reason === "string")
    || typeof value.submitted_at !== "string") {
    throw new WalletPaymentError("The Job response was invalid after payment. Check Job history before retrying.", true);
  }
  return value as unknown as JobResponse;
}

async function ask(provider: Eip1193Provider, method: string, params?: readonly unknown[]): Promise<unknown> {
  try {
    return await provider.request(params === undefined ? { method } : { method, params });
  } catch (error) {
    if (isObject(error) && error.code === 4001) throw new WalletPaymentError("Bạn đã hủy yêu cầu trong ví.");
    throw new WalletPaymentError("Chưa xác định được kết quả từ ví. Hãy kiểm tra hoạt động của ví trước khi thử lại.", true);
  }
}

export async function requestLocalWalletAccount(provider: Eip1193Provider): Promise<string | undefined> {
  try {
    let accounts = await provider.request({ method: "eth_accounts" });
    if (Array.isArray(accounts) && accounts.length === 0) {
      accounts = await provider.request({ method: "eth_requestAccounts" });
    }
    return Array.isArray(accounts) && validAddress(accounts[0]) ? accounts[0] : undefined;
  } catch (error) {
    if (isObject(error) && error.code === 4001) throw new WalletPaymentError("Bạn đã hủy yêu cầu kết nối ví.");
    throw new WalletPaymentError("Chưa kiểm tra được quyền truy cập tài khoản MetaMask. Hãy mở ví và thử lại.");
  }
}

function addressWord(address: string): string {
  return address.slice(2).toLowerCase().padStart(64, "0");
}

function isRpcQuantity(value: unknown): value is string {
  return typeof value === "string" && /^0x(?:0|[1-9a-f][0-9a-f]*)$/i.test(value);
}

export interface LocalWalletOverview {
  address: string;
  balanceBaseUnits: string;
}

export async function readLocalWalletOverview(send: AuthorizedFetch, signal: AbortSignal): Promise<LocalWalletOverview | null> {
  const response = await send("/api/test-profile/wallet-payment/chain-status", {
    method: "GET", signal: AbortSignal.any([signal, AbortSignal.timeout(6000)]),
  });
  if (response.status === 409) return null;
  if (!response.ok) throw new WalletPaymentError("Không tải được số dư FXTC.");
  const raw: unknown = await response.json();
  if (!isObject(raw) || !validAddress(raw.payer)
    || typeof raw.balance_base_units !== "string" || !/^(?:0|[1-9][0-9]*)$/.test(raw.balance_base_units)) {
    throw new WalletPaymentError("Số dư FXTC không hợp lệ.");
  }
  return { address: raw.payer, balanceBaseUnits: raw.balance_base_units };
}
async function readPaymentChainStatus(send: AuthorizedFetch, payer: string, hash?: string, timeoutMs = 6000) {
  const query = hash ? `?tx_hash=${encodeURIComponent(hash)}` : "";
  const response = await send(`/api/test-profile/wallet-payment/chain-status${query}`, {
    method: "GET", cache: "no-store", signal: AbortSignal.timeout(timeoutMs),
  });
  if (!response.ok) throw new Error("Anvil status unavailable");
  const value: unknown = await response.json();
  if (!isObject(value) || !validAddress(value.payer) || value.payer.toLowerCase() !== payer.toLowerCase()
    || !isRpcQuantity(value.latest_nonce) || !isRpcQuantity(value.pending_nonce)
    || BigInt(value.pending_nonce) < BigInt(value.latest_nonce)
    || (value.transaction_state !== "unknown" && value.transaction_state !== "pending"
      && value.transaction_state !== "confirmed" && value.transaction_state !== "reverted")
    || (value.transaction_state === "pending" ? !isRpcQuantity(value.transaction_nonce) : value.transaction_nonce !== null)) {
    throw new Error("Invalid Anvil status");
  }
  return value;
}

export function walletChainLabel(chain: unknown): string {
  if (isAnvilLocalChain(chain)) return "Anvil local (31337)";
  if (typeof chain === "string" && /^0x[0-9a-f]{1,16}$/i.test(chain)) return `Chain ID ${BigInt(chain)}`;
  return "Chưa xác định mạng";
}

async function requireAnvil(provider: Eip1193Provider) {
  const chain = await ask(provider, "eth_chainId");
  if (!isAnvilLocalChain(chain)) {
    throw new WalletAnvilNetworkError(`Ví báo ${walletChainLabel(chain)}. Cần Anvil local (31337). Chưa gửi giao dịch.`);
  }
}

async function requirePayer(provider: Eip1193Provider, payer: string) {
  const accounts = await ask(provider, "eth_accounts");
  if (!Array.isArray(accounts) || !validAddress(accounts[0]) || accounts[0].toLowerCase() !== payer.toLowerCase()) {
    throw new WalletPaymentError("Tài khoản đang mở trong ví đã thay đổi.");
  }
}

async function prepareNonce(provider: Eip1193Provider, send: AuthorizedFetch, from: string, amount: bigint) {
  const chainStatus = await readPaymentChainStatus(send, from).catch(() => null);
  if (!chainStatus || !isRpcQuantity(chainStatus.latest_nonce) || !isRpcQuantity(chainStatus.pending_nonce)) {
    throw new WalletPaymentError("API demo chưa đọc được số giao dịch từ Anvil. Chưa gửi giao dịch.");
  }
  const { latest_nonce: latestNonce, pending_nonce: pendingNonce, balance_base_units: balance } = chainStatus;
  if (typeof balance !== "string" || !/^(?:0|[1-9][0-9]*)$/.test(balance)) {
    throw new WalletPaymentError("API demo chưa xác minh được số dư FXTC. Chưa gửi giao dịch.");
  }
  if (BigInt(balance) < amount) {
    throw new WalletPaymentError("Số dư FXTC không đủ. Hãy giảm thời lượng thuê hoặc nhận thêm FXTC demo.");
  }
  if (BigInt(pendingNonce) > BigInt(latestNonce)) {
    throw new WalletPaymentError("Ví đang có giao dịch chờ xác nhận trên Anvil. Kiểm tra hoạt động của ví trước khi thử lại.", true);
  }
  await requirePayer(provider, from);
  await requireAnvil(provider);
  return pendingNonce;
}

async function sendLocalPaymentTransaction(
  provider: Eip1193Provider,
  transaction: { from: string; to: string; data: string; nonce: string },
): Promise<string> {
  const hash = await ask(provider, "eth_sendTransaction", [{ ...transaction, chainId: ANVIL_LOCAL_CHAIN_ID }]);
  if (!validBytes32(hash)) {
    throw new WalletPaymentError("Ví trả về mã giao dịch không hợp lệ. Kiểm tra hoạt động của ví trước khi thử lại.", true);
  }
  return hash;
}

async function waitForReceipt(send: AuthorizedFetch, payer: string, hash: string, timeoutMs: number): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  for (let remaining = deadline - Date.now(); remaining > 0; remaining = deadline - Date.now()) {
    const state = await readPaymentChainStatus(send, payer, hash, Math.min(remaining, 6000)).catch(() => null);
    if (state?.transaction_state === "confirmed") return;
    if (state?.transaction_state === "reverted") {
      throw new WalletPaymentError("Giao dịch thất bại trên Anvil. Hệ thống chưa ghi nhận thanh toán.");
    }
    if (state?.transaction_state === "pending" && isRpcQuantity(state.transaction_nonce)
      && isRpcQuantity(state.pending_nonce) && BigInt(state.transaction_nonce) > BigInt(state.pending_nonce)) {
      throw new WalletPaymentError(
        "Ví đã gửi số thứ tự " + BigInt(state.transaction_nonce) + " nhưng Anvil đang chờ " + BigInt(state.pending_nonce)
          + ". Kiểm tra giao dịch trong MetaMask trước khi thử lại.",
        true,
      );
    }
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, Math.min(deadline - Date.now(), 1000))));
  }
  throw new WalletPaymentError("Chưa nhận được xác nhận giao dịch từ Anvil. Kiểm tra hoạt động của ví trước khi thử lại.", true);
}

export async function payLocalEscrow(options: {
  provider: Eip1193Provider;
  send: AuthorizedFetch;
  intent: { listing_id: string; gpu_count: number; duration_seconds: number; idempotency_key: string };
  waitTimeoutMs?: number;
  onProgress?: WalletPaymentProgress;
}): Promise<WalletPaymentResult> {
  const { provider, send, intent, onProgress } = options;
  onProgress?.("wallet");
  const adapter = createWalletAdapter({ provider, send });
  const payer = await requestLocalWalletAccount(provider);
  if (!payer) throw new WalletPaymentError("Kết nối tài khoản Anvil trong MetaMask trước khi đặt thuê.");
  let binding;
  try {
    binding = await adapter.currentBinding();
  } catch (error) {
    if (error instanceof WalletAdapterError) throw new WalletPaymentError("Verify the linked wallet and retry.");
    throw new WalletPaymentError("Could not verify the linked wallet.");
  }
  if (!binding || binding.chain_id !== 31337 || binding.address.toLowerCase() !== payer.toLowerCase()) {
    throw new WalletPaymentError("The connected account is not the wallet linked to this Client account.");
  }

  async function requestQuote() {
    let response: Response;
    try {
      response = await send("/api/test-profile/wallet-payment/quote", {
        method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(intent),
      });
    } catch {
      throw new WalletPaymentError("Could not request a fresh local payment quote. No transaction was sent.");
    }
    if (!response.ok) throw new WalletPaymentError("The local payment quote is unavailable. No transaction was sent.");
    let raw: unknown;
    try { raw = await response.json(); } catch {
      throw new WalletPaymentError("The local payment quote response was invalid. No transaction was sent.");
    }
    return parseQuote(raw);
  }

  async function preparePayment(payer: string) {
    await requireAnvil(provider);
    const quote = await requestQuote();
    if (quote.payer.toLowerCase() !== payer.toLowerCase()) {
      throw new WalletPaymentError("The quote is for a different wallet. No transaction was sent.");
    }
    await requirePayer(provider, payer);
    await requireAnvil(provider);
    const amount = BigInt(quote.amount_base_units);
    const allowanceData = `0xdd62ed3e${addressWord(payer)}${addressWord(quote.escrow_contract)}`;
    const allowanceRaw = await provider.request({
      method: "eth_call", params: [{ to: quote.token_contract, data: allowanceData }, "latest"],
    }).catch(() => null);
    await requireAnvil(provider);
    if (typeof allowanceRaw !== "string" || !/^0x[0-9a-fA-F]{64}$/.test(allowanceRaw)) {
      throw new WalletPaymentError("Chưa đọc được hạn mức FXTC trên Anvil. Chưa gửi giao dịch.");
    }
    const nonce = await prepareNonce(provider, send, payer, amount);
    return { quote, amount, needsApproval: BigInt(allowanceRaw) < amount, nonce };
  }

  // Only preflight can restart. Once the wallet sees a send request, its outcome may be unknown.
  const prepared = await preparePayment(payer).catch(async (error: unknown) => {
    if (!(error instanceof WalletAnvilNetworkError) || !isLoopbackPage()) throw error;
    try {
      await switchToAnvilLocal(provider);
    } catch (switchError) {
      if (!(switchError instanceof WalletPaymentError)) throw switchError;
      throw new WalletAnvilNetworkError(`${switchError.message} Chưa gửi giao dịch.`);
    }
    return preparePayment(payer);
  });
  const { quote, amount, needsApproval } = prepared;
  let nonce = prepared.nonce;
  let approvalTransactionHash: string | undefined;
  if (needsApproval) {
    onProgress?.("approval");
    const approveData = `0x095ea7b3${addressWord(quote.escrow_contract)}${amount.toString(16).padStart(64, "0")}`;
    approvalTransactionHash = await sendLocalPaymentTransaction(provider, {
      from: payer, to: quote.token_contract, data: approveData, nonce,
    });
    onProgress?.("confirmation");
    await waitForReceipt(send, payer, approvalTransactionHash, options.waitTimeoutMs ?? 90_000);
    try {
      await requireAnvil(provider);
      nonce = await prepareNonce(provider, send, payer, amount);
    } catch (error) {
      if (error instanceof WalletAnvilNetworkError) {
        throw new WalletAnvilNetworkError("Đã cấp quyền dùng FXTC, chưa chuyển tiền vào escrow. " + error.message);
      }
      throw error;
    }
  }

  onProgress?.("funding");
  const fundHash = await sendLocalPaymentTransaction(provider, {
    from: payer, to: quote.escrow_contract, data: quote.fund_calldata, nonce,
  });
  onProgress?.("confirmation");
  await waitForReceipt(send, payer, fundHash, options.waitTimeoutMs ?? 90_000);
  onProgress?.("recording");
  let submitted: Response;
  try {
    submitted = await send("/api/test-profile/wallet-payment/submit", {
      method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({ ...intent, escrow_id: quote.escrow_id, fund_transaction_hash: fundHash }),
    });
  } catch {
    throw new WalletPaymentError(`Khoản tiền đã vào escrow local (${quote.escrow_id}); chưa xác nhận được Job. Giữ nguyên mã escrow và kiểm tra danh sách Job.`, true);
  }
  if (!submitted.ok) {
    throw new WalletPaymentError(`Khoản tiền đã vào escrow local (${quote.escrow_id}); Job chưa xác nhận. Kiểm tra danh sách Job trước khi thử lại.`, true);
  }
  let jobRaw: unknown;
  try { jobRaw = await submitted.json(); } catch {
    throw new WalletPaymentError(`Khoản tiền đã vào escrow local (${quote.escrow_id}); phản hồi Job không hợp lệ. Kiểm tra lịch sử Job.`, true);
  }
  const job = parsePaidJob(jobRaw);
  try {
    window.localStorage.setItem(`gpm.local-test-profile.payment.${job.id}`, quote.escrow_id);
  } catch {
    // The escrow identifier is public chain data. The successful submit result still stands;
    // a storage restriction only removes the convenient payment history lookup after reload.
  }
  return {
    approvalTransactionHash,
    fundTransactionHash: fundHash,
    escrowId: quote.escrow_id,
    amountBaseUnits: quote.amount_base_units,
    payee: quote.payee,
    job,
  };
}

export async function readLocalJobPayment(options: {
  jobId: string;
  send: AuthorizedFetch;
}): Promise<WalletPaymentStatus | null> {
  if (!config.walletPaymentTestEnabled) return null;
  let escrowId: string | null;
  try {
    escrowId = window.localStorage.getItem(`gpm.local-test-profile.payment.${options.jobId}`);
  } catch {
    return null;
  }
  if (!escrowId || !validBytes32(escrowId)) return null;
  let response: Response;
  try {
    response = await options.send(
      `/api/test-profile/wallet-payment/jobs/${encodeURIComponent(options.jobId)}?escrow_id=${encodeURIComponent(escrowId)}`,
      { headers: { Accept: "application/json" }, cache: "no-store" },
    );
  } catch {
    throw new WalletPaymentError("Không tải được trạng thái thanh toán local.");
  }
  if (!response.ok) throw new WalletPaymentError("API chưa xác minh được escrow của Job này.");
  let value: unknown;
  try { value = await response.json(); } catch {
    throw new WalletPaymentError("Trạng thái escrow trả về không hợp lệ.");
  }
  if (!isObject(value) || !exactKeys(value, ["job_id", "escrow_id", "escrow_state", "amount_base_units", "payer", "payee"])
    || value.job_id !== options.jobId || value.escrow_id !== escrowId.toLowerCase()
    || (value.escrow_state !== "BOUND" && value.escrow_state !== "PAID" && value.escrow_state !== "REFUNDED")
    || typeof value.amount_base_units !== "string" || !/^[1-9][0-9]*$/.test(value.amount_base_units)
    || !validAddress(value.payer) || !validAddress(value.payee)) {
    throw new WalletPaymentError("Trạng thái escrow trả về không hợp lệ.");
  }
  return value as unknown as WalletPaymentStatus;
}
