import { useEffect, useState } from "react";

import { createAuthorizedFetch } from "../../api/authorizedFetch";
import { createWalletAdapter, WalletAdapterError } from "../../api/wallet";
import type { WalletCurrentBindingResponse } from "../../api/wallet.types";
import { config } from "../../config";
import {
  claimLocalTokens, getLocalWalletProvider, isAnvilLocalChain, observeWalletChain,
  requestLocalWalletAccount, switchToAnvilLocal, walletChainLabel, WalletPaymentError,
} from "../../api/walletPayment";
import type { AuthUser, UserRole } from "../../api/auth";
import type { SessionStore } from "../../api/session";

const roleLabels: Record<UserRole, string> = {
  CLIENT: "Client — thuê GPU",
  WORKER: "Worker — cho thuê GPU",
  ADMIN: "Admin — quản lý demo",
};

interface Props {
  store: SessionStore;
  user: AuthUser;
}

export function AccountPanel({ store, user }: Props) {
  const [busy, setBusy] = useState(false);
  const [claimBusy, setClaimBusy] = useState(false);
  const [switchBusy, setSwitchBusy] = useState(false);
  const [walletBinding, setWalletBinding] = useState<WalletCurrentBindingResponse | null>(null);
  const [walletMessage, setWalletMessage] = useState<string | null>(null);
  const [claimMessage, setClaimMessage] = useState<string | null>(null);

  const [walletOpen, setWalletOpen] = useState(false);
  const [walletChain, setWalletChain] = useState<unknown>(null);

  useEffect(() => {
    if (!walletOpen || busy || switchBusy || claimBusy) return;
    const provider = getLocalWalletProvider();
    if (!provider) {
      setWalletChain(null);
      return;
    }
    return observeWalletChain(provider, (chain) => setWalletChain(typeof chain === "string" ? chain : null));
  }, [walletOpen, busy, switchBusy, claimBusy]);

  async function signOut() {
    setBusy(true);
    await store.signOut();
  }

  async function switchNetwork() {
    const provider = getLocalWalletProvider();
    if (!provider) {
      setWalletMessage("Mở Foxism trong trình duyệt đã cài MetaMask để chuyển mạng.");
      return;
    }
    setSwitchBusy(true);
    setWalletMessage(null);
    setClaimMessage(null);
    try {
      await switchToAnvilLocal(provider);
      setWalletMessage(null);
    } catch (error) {
      setWalletMessage(error instanceof WalletPaymentError ? error.message : "Chưa kiểm tra được mạng trong ví.");
    } finally {
      setSwitchBusy(false);
    }
  }
  async function linkLocalWallet() {
    const provider = getLocalWalletProvider();
    if (!provider || config.walletTestChainId === null) {
      setWalletMessage("Hãy thêm ví trình duyệt và chọn mạng Anvil local trước.");
      return;
    }
    setBusy(true);
    setWalletMessage(null);
    setClaimMessage(null);
    try {
      const address = await requestLocalWalletAccount(provider);
      if (typeof address !== "string") throw new Error("wallet account missing");
      const adapter = createWalletAdapter({ provider, send: createAuthorizedFetch(store) });
      const current = await adapter.currentBinding();
      if (current?.address.toLowerCase() === address.toLowerCase()
        && current.chain_id === config.walletTestChainId) {
        setWalletBinding(current);
        setWalletMessage("Đã xác minh địa chỉ ví liên kết.");
        return;
      }
      const linked = await adapter.linkWallet({ address, expectedChainId: config.walletTestChainId });
      const binding = await adapter.currentBinding();
      if (!binding || binding.binding_id !== linked.binding_id) {
        throw new Error("wallet binding could not be confirmed");
      }
      setWalletBinding(binding);
      setWalletMessage("Đã liên kết ví Anvil local. Việc này chưa thực hiện thanh toán.");
    } catch (error) {
      setWalletMessage(
        error instanceof WalletAdapterError || error instanceof WalletPaymentError
          ? error.message
          : "Không xác nhận được ví local. Hãy kiểm tra tài khoản và thử lại.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function requestLocalTokens() {
    const provider = getLocalWalletProvider();
    if (!provider) {
      setClaimMessage("Cài ví trình duyệt và kết nối mạng Anvil local trước.");
      return;
    }
    setClaimBusy(true);
    setClaimMessage(null);
    try {
      const result = await claimLocalTokens({ provider, send: createAuthorizedFetch(store) });
      const tokens = BigInt(result.amountBaseUnits) / 1_000_000_000_000_000_000n;
      setClaimMessage(result.alreadyClaimed
        ? `Tài khoản đã nhận ${tokens} FXTC trong ngày local này.`
        : `Đã cấp ${tokens} FXTC vào ví local của bạn.`);
    } catch (error) {
      setClaimMessage(error instanceof WalletPaymentError ? error.message : "Không xác nhận được Faucet local.");
    } finally {
      setClaimBusy(false);
    }
  }

  return (
    <section className="auth-account" aria-label="Tài khoản hiện tại">
      <dl>
        <dt>Đăng nhập với</dt>
        <dd>{user.loginName}</dd>
        <dt>Vai trò</dt>
        <dd>{roleLabels[user.role]}</dd>
      </dl>
      {config.walletTestChainId !== null && user.role === "CLIENT" && (
        <details className="auth-wallet-test" onToggle={(event) => setWalletOpen(event.currentTarget.open)}>
          <summary className="fx-button">Ví local</summary>
          <div className="auth-wallet-content">
            <p className="auth-hint">Mạng ví · {walletChainLabel(walletChain)}</p>
            {walletBinding && <p className="auth-wallet-address">Đã liên kết: {walletBinding.address}</p>}
            {config.walletPaymentTestEnabled && !isAnvilLocalChain(walletChain) && (
              <button type="button" className="fx-button" onClick={switchNetwork} disabled={switchBusy || busy || claimBusy}>
                {switchBusy ? "Đang chờ ví…" : "Chuyển sang Anvil local"}
              </button>
            )}
            <button type="button" className="fx-button" onClick={linkLocalWallet} disabled={busy || switchBusy || claimBusy}>
              {busy ? "Đang xác minh ví…" : walletBinding ? "Xác minh lại ví" : "Kết nối ví local"}
            </button>
            {walletMessage && <p className="auth-notice" role="status">{walletMessage}</p>}
            {config.walletPaymentTestEnabled && user.role === "CLIENT" && (
              <>
                <button type="button" className="fx-button" onClick={requestLocalTokens} disabled={busy || switchBusy || claimBusy || !walletBinding}>
                  {claimBusy ? "Đang cấp FXTC…" : "Nhận FXTC demo"}
                </button>
                {claimMessage && <p className="auth-notice" role="status">{claimMessage}</p>}
              </>
            )}
            <p className="auth-hint">Liên kết ví không tự trừ token. Thanh toán chỉ xuất hiện cùng một Job trong chế độ local demo.</p>
          </div>
        </details>
      )}
      <button type="button" className="fx-button" onClick={signOut} disabled={busy}>Đăng xuất</button>
      {/* Approved limitation that the UI must disclose (API Contract section 4.4). */}
      <p className="fx-visually-hidden">
        Đăng xuất xóa phiên khỏi trình duyệt này. Máy chủ không thu hồi mã đã cấp: nếu mã bị sao chép,
        nó vẫn dùng được tới khi hết hạn (tối đa 15 phút). Tải lại trang cũng sẽ đăng xuất.
      </p>
    </section>
  );
}
