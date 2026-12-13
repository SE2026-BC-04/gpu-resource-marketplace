// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {IAccessControl} from "@openzeppelin/contracts/access/IAccessControl.sol";
import {
    IAccessControlDefaultAdminRules
} from "@openzeppelin/contracts/access/extensions/IAccessControlDefaultAdminRules.sol";

import {ComputeToken} from "../src/ComputeToken.sol";
import {GPURegistry} from "../src/GPURegistry.sol";
import {JobEscrow} from "../src/JobEscrow.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// Shared setup: the real ComputeToken and GPURegistry, one active provider and one funded payer balance.
/// Every number here is a test value.
abstract contract EscrowFixture is BaseTest {
    address internal constant GOVERNANCE = address(0xA11CE);
    address internal constant BINDER = address(0xB1DE);
    address internal constant SETTLER = address(0x5E77);
    address internal constant PAUSER = address(0xFA05);
    address internal constant REGISTRAR = address(0x4E61);
    address internal constant MINTER = address(0x3147);
    address internal constant PAYER = address(0xCA11);
    address internal constant PAYEE = address(0xBEEF);
    address internal constant STRANGER = address(0xBAD);

    uint256 internal constant SIGNER_KEY = 0xA11;
    uint256 internal constant OTHER_KEY = 0xB22;

    bytes32 internal constant DEPLOYMENT = keccak256("escrow-test-deployment");
    bytes32 internal constant REF = keccak256("provider-ref");
    bytes32 internal constant ID = keccak256("escrow-1");
    uint64 internal constant TTL = 3600;
    uint256 internal constant START = 1_800_000_000;
    uint256 internal constant CLAIM = 100e18;
    uint256 internal constant AMOUNT = 40e18;

    ComputeToken internal token;
    GPURegistry internal registry;
    JobEscrow internal escrow;
    address internal signer;
    uint256 private _claims;
    uint256 private _registryActions;

    function setUp() public virtual {
        vm.warp(START);
        signer = vm.addr(SIGNER_KEY);
        token = new ComputeToken(
            "Test Credit (test only)", "TFXTC", 18, 1_000_000e18, CLAIM, 1_000_000e18, DEPLOYMENT, 1 days, GOVERNANCE
        );
        registry = new GPURegistry(DEPLOYMENT, 1 days, GOVERNANCE);
        escrow = new JobEscrow(address(token), address(registry), DEPLOYMENT, TTL, 1 days, GOVERNANCE);

        _grant(address(token), token.FAUCET_MINTER_ROLE(), MINTER);
        _grant(address(registry), registry.REGISTRAR_ROLE(), REGISTRAR);
        _grant(address(escrow), escrow.QUOTE_SIGNER_ROLE(), signer);
        _grant(address(escrow), escrow.BINDER_ROLE(), BINDER);
        _grant(address(escrow), escrow.SETTLEMENT_ROLE(), SETTLER);
        _grant(address(escrow), escrow.PAUSER_ROLE(), PAUSER);

        vm.prank(REGISTRAR);
        registry.registerProvider(REF, PAYEE, _registryAction());
        _mint(PAYER, CLAIM);
        vm.prank(PAYER);
        token.approve(address(escrow), CLAIM);
    }

    function _grant(address target, bytes32 role, address account) internal {
        vm.prank(GOVERNANCE);
        IAccessControl(target).grantRole(role, account);
    }

    function _registryAction() internal returns (bytes32) {
        return keccak256(abi.encode("registry", ++_registryActions));
    }

    function _mint(address to, uint256 atLeast) internal {
        for (uint256 minted = 0; minted < atLeast; minted += CLAIM) {
            uint64 epoch = uint64(block.timestamp / 1 days);
            vm.prank(MINTER);
            token.mintClaim(keccak256(abi.encode("claim", ++_claims)), to, epoch, uint64((epoch + 1) * 1 days));
        }
    }

    function _quote() internal view returns (JobEscrow.Quote memory) {
        return JobEscrow.Quote({
            escrowId: ID,
            payer: PAYER,
            payee: PAYEE,
            amount: AMOUNT,
            expiresAt: uint64(START + 1800),
            providerRef: REF,
            providerVersion: 1,
            deploymentId: DEPLOYMENT
        });
    }

    /// EIP-712 digest computed here, independently of the contract (SIGNING.md section 1.1).
    function _digest(JobEscrow.Quote memory quote) internal view returns (bytes32) {
        bytes32 domain = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256("Foxism Job Escrow"),
                keccak256("1"),
                block.chainid,
                address(escrow)
            )
        );
        bytes32 structHash = keccak256(abi.encode(escrow.quoteTypeHash(), quote));
        return keccak256(abi.encodePacked(hex"1901", domain, structHash));
    }

    function _sign(uint256 key, JobEscrow.Quote memory quote) internal view returns (bytes memory) {
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(key, _digest(quote));
        return abi.encodePacked(r, s, v);
    }

    function _fund(JobEscrow.Quote memory quote) internal {
        bytes memory signature = _sign(SIGNER_KEY, quote);
        vm.prank(quote.payer);
        escrow.fund(quote, signature);
    }

    /// The quote signed by the quote signer must be refused with `selector` when its payer sends it, and nothing moves.
    function _refused(JobEscrow.Quote memory quote, bytes4 selector) internal {
        _refusedSigned(quote, _sign(SIGNER_KEY, quote), quote.payer, selector);
    }

    function _refusedSigned(JobEscrow.Quote memory quote, bytes memory signature, address caller, bytes4 selector)
        internal
    {
        bytes32 before = _snapshot(quote.escrowId, bytes32(0));
        vm.prank(caller);
        vm.expectRevert(selector);
        escrow.fund(quote, signature);
        assertEq(_snapshot(quote.escrowId, bytes32(0)), before, "a refused fund changed state");
    }

    /// Everything a failed call must leave as it was: the record, the totals, the balances and the action digest.
    function _snapshot(bytes32 escrowId, bytes32 actionId) internal view returns (bytes32) {
        return keccak256(
            abi.encode(
                escrow.getEscrow(escrowId),
                escrow.totalHeld(),
                escrow.actionDigestOf(actionId),
                token.balanceOf(address(escrow)),
                token.balanceOf(PAYER),
                token.balanceOf(PAYEE),
                token.allowance(PAYER, address(escrow)),
                escrow.fundingPaused()
            )
        );
    }

    function _assertState(bytes32 escrowId, JobEscrow.EscrowState state) internal view {
        assertEq(uint256(escrow.getEscrow(escrowId).state), uint256(state), "state");
    }

    function _unauthorized(address account, bytes32 role) internal pure returns (bytes memory) {
        return abi.encodeWithSelector(IAccessControl.AccessControlUnauthorizedAccount.selector, account, role);
    }
}

contract JobEscrowConfigTest is EscrowFixture {
    function test_immutable_configuration() public view {
        assertEq(escrow.token(), address(token), "token");
        assertEq(escrow.registry(), address(registry), "registry");
        assertEq(escrow.deploymentId(), DEPLOYMENT, "deploymentId");
        assertEq(uint256(escrow.maxQuoteTtl()), TTL, "ttl");
        assertEq(
            escrow.quoteTypeHash(),
            0x241b0d7102c2c91a1a4371d419320863f254fe4a3ad9745598bf98c0be7a52c8,
            "quote type hash"
        );
        assertEq(escrow.defaultAdmin(), GOVERNANCE, "governance");
        assertTrue(!escrow.fundingPaused(), "not paused");
        assertEq(escrow.totalHeld(), 0, "nothing held");
    }

    function test_role_ids() public view {
        assertEq(escrow.QUOTE_SIGNER_ROLE(), keccak256("QUOTE_SIGNER_ROLE"), "signer");
        assertEq(escrow.BINDER_ROLE(), keccak256("BINDER_ROLE"), "binder");
        assertEq(escrow.SETTLEMENT_ROLE(), keccak256("SETTLEMENT_ROLE"), "settlement");
        assertEq(escrow.PAUSER_ROLE(), keccak256("PAUSER_ROLE"), "pauser");
    }

    function test_constructor_refuses_zero_token() public {
        vm.expectRevert(JobEscrow.ZeroValue.selector);
        new JobEscrow(address(0), address(registry), DEPLOYMENT, TTL, 1 days, GOVERNANCE);
    }

    function test_constructor_refuses_zero_registry() public {
        vm.expectRevert(JobEscrow.ZeroValue.selector);
        new JobEscrow(address(token), address(0), DEPLOYMENT, TTL, 1 days, GOVERNANCE);
    }

    function test_constructor_refuses_zero_deploymentId() public {
        vm.expectRevert(JobEscrow.ZeroValue.selector);
        new JobEscrow(address(token), address(registry), bytes32(0), TTL, 1 days, GOVERNANCE);
    }

    function test_constructor_refuses_zero_max_quote_ttl() public {
        vm.expectRevert(JobEscrow.ZeroValue.selector);
        new JobEscrow(address(token), address(registry), DEPLOYMENT, 0, 1 days, GOVERNANCE);
    }

    function test_constructor_keeps_the_library_governance_check() public {
        vm.expectRevert(
            abi.encodeWithSelector(
                IAccessControlDefaultAdminRules.AccessControlInvalidDefaultAdmin.selector, address(0)
            )
        );
        new JobEscrow(address(token), address(registry), DEPLOYMENT, TTL, 1 days, address(0));
    }
}

contract JobEscrowPauseTest is EscrowFixture {
    event FundingPaused(address indexed by);
    event FundingResumed(address indexed by);

    function test_pause_and_resume() public {
        vm.expectEmit(address(escrow));
        emit FundingPaused(PAUSER);
        vm.prank(PAUSER);
        escrow.pauseFunding();
        assertTrue(escrow.fundingPaused(), "paused");

        vm.expectEmit(address(escrow));
        emit FundingResumed(GOVERNANCE);
        vm.prank(GOVERNANCE);
        escrow.resumeFunding();
        assertTrue(!escrow.fundingPaused(), "resumed");
    }

    /// A STATICCALL succeeds only when the call writes no storage and emits no log, so it shows a silent no-op.
    function _silent(address by, bytes4 selector) private returns (bool ok) {
        vm.prank(by);
        (ok,) = address(escrow).staticcall(abi.encodeWithSelector(selector));
    }

    function test_pause_while_paused_succeeds_without_an_event() public {
        assertTrue(!_silent(PAUSER, JobEscrow.pauseFunding.selector), "control: the first pause has an effect");
        vm.prank(PAUSER);
        escrow.pauseFunding();
        assertTrue(_silent(PAUSER, JobEscrow.pauseFunding.selector), "pause while paused has no effect");
        assertTrue(escrow.fundingPaused(), "still paused");
    }

    function test_resume_while_not_paused_succeeds_without_an_event() public {
        assertTrue(_silent(GOVERNANCE, JobEscrow.resumeFunding.selector), "resume while open has no effect");
        vm.prank(PAUSER);
        escrow.pauseFunding();
        assertTrue(!_silent(GOVERNANCE, JobEscrow.resumeFunding.selector), "control: the first resume has an effect");
    }

    /// Authorization is checked even when the call would change nothing.
    function test_pause_needs_the_role_also_as_a_no_op() public {
        bytes memory refusal = _unauthorized(GOVERNANCE, escrow.PAUSER_ROLE());
        for (uint256 i = 0; i < 2; i++) {
            vm.prank(GOVERNANCE);
            vm.expectRevert(refusal);
            escrow.pauseFunding();
            vm.prank(PAUSER);
            escrow.pauseFunding();
        }
    }

    function test_resume_is_governance_only_also_as_a_no_op() public {
        vm.prank(PAUSER);
        vm.expectRevert(_unauthorized(PAUSER, bytes32(0)));
        escrow.resumeFunding();
        vm.prank(PAUSER);
        escrow.pauseFunding();
        vm.prank(PAUSER);
        vm.expectRevert(_unauthorized(PAUSER, bytes32(0)));
        escrow.resumeFunding();
        assertTrue(escrow.fundingPaused(), "still paused");
    }
}

contract JobEscrowFundTest is EscrowFixture {
    event EscrowFunded(
        bytes32 indexed escrowId, address indexed payer, address indexed payee, uint256 amount, uint64 expiresAt
    );

    function test_fund_stores_the_terms_and_pulls_the_exact_amount() public {
        JobEscrow.Quote memory quote = _quote();
        bytes memory signature = _sign(SIGNER_KEY, quote);
        vm.expectEmit(address(escrow));
        emit EscrowFunded(ID, PAYER, PAYEE, AMOUNT, quote.expiresAt);
        vm.prank(PAYER);
        escrow.fund(quote, signature);

        JobEscrow.Escrow memory stored = escrow.getEscrow(ID);
        _assertState(ID, JobEscrow.EscrowState.FUNDED);
        assertEq(stored.payer, PAYER, "payer");
        assertEq(stored.payee, PAYEE, "payee");
        assertEq(stored.amount, AMOUNT, "amount");
        assertEq(uint256(stored.expiresAt), quote.expiresAt, "expiresAt");
        assertEq(stored.providerRef, REF, "ref");
        assertEq(uint256(stored.providerVersion), 1, "version");
        assertEq(escrow.totalHeld(), AMOUNT, "held");
        assertEq(token.balanceOf(address(escrow)), AMOUNT, "balance");
        assertEq(token.balanceOf(PAYER), CLAIM - AMOUNT, "payer balance");
        assertEq(token.allowance(PAYER, address(escrow)), CLAIM - AMOUNT, "allowance");
    }

    function test_unused_id_reads_as_none() public view {
        JobEscrow.Escrow memory stored = escrow.getEscrow(keccak256("unused"));
        assertEq(uint256(stored.state), 0, "state");
        assertEq(stored.payer, address(0), "payer");
        assertEq(stored.amount, 0, "amount");
    }

    function test_only_the_quoted_payer_funds() public {
        JobEscrow.Quote memory quote = _quote();
        _refusedSigned(quote, _sign(SIGNER_KEY, quote), STRANGER, JobEscrow.PayerMismatch.selector);
    }

    function test_funding_paused() public {
        vm.prank(PAUSER);
        escrow.pauseFunding();
        _refused(_quote(), JobEscrow.FundingIsPaused.selector);
    }

    function test_zero_escrowId() public {
        JobEscrow.Quote memory quote = _quote();
        quote.escrowId = bytes32(0);
        _refused(quote, JobEscrow.ZeroValue.selector);
    }

    function test_zero_amount() public {
        JobEscrow.Quote memory quote = _quote();
        quote.amount = 0;
        _refused(quote, JobEscrow.ZeroValue.selector);
    }

    function test_escrowId_is_funded_once() public {
        _fund(_quote());
        _refused(_quote(), JobEscrow.EscrowAlreadyUsed.selector);
        JobEscrow.Quote memory other = _quote();
        other.amount = 1e18;
        _refused(other, JobEscrow.EscrowAlreadyUsed.selector);
    }

    function test_signature_of_another_key() public {
        JobEscrow.Quote memory quote = _quote();
        _refusedSigned(quote, _sign(OTHER_KEY, quote), PAYER, JobEscrow.InvalidQuoteSignature.selector);
    }

    function test_wrong_deployment_signed_by_the_quote_signer() public {
        JobEscrow.Quote memory quote = _quote();
        quote.deploymentId = keccak256("another deployment");
        _refused(quote, JobEscrow.WrongDeployment.selector);
    }

    function test_provider_must_match() public {
        JobEscrow.Quote memory quote = _quote();
        quote.providerRef = keccak256("unknown");
        _refused(quote, JobEscrow.ProviderMismatch.selector);
        quote = _quote();
        quote.providerVersion = 2;
        _refused(quote, JobEscrow.ProviderMismatch.selector);
        quote = _quote();
        quote.payee = STRANGER;
        _refused(quote, JobEscrow.ProviderMismatch.selector);
    }

    function test_provider_must_be_active() public {
        vm.prank(REGISTRAR);
        registry.deactivateProvider(REF, 1, _registryAction());
        JobEscrow.Quote memory quote = _quote();
        quote.providerVersion = 2;
        _refused(quote, JobEscrow.ProviderMismatch.selector);
    }

    function test_expiry_boundary() public {
        JobEscrow.Quote memory quote = _quote();
        vm.warp(quote.expiresAt);
        _refused(quote, JobEscrow.QuoteExpired.selector);
        vm.warp(uint256(quote.expiresAt) + 1);
        _refused(quote, JobEscrow.QuoteExpired.selector);
        vm.warp(uint256(quote.expiresAt) - 1);
        _fund(quote);
        _assertState(ID, JobEscrow.EscrowState.FUNDED);
    }

    function test_ttl_boundary() public {
        JobEscrow.Quote memory quote = _quote();
        quote.expiresAt = uint64(START + TTL + 1);
        _refused(quote, JobEscrow.QuoteTtlTooLong.selector);
        quote.expiresAt = uint64(START + TTL);
        _fund(quote);
        _assertState(ID, JobEscrow.EscrowState.FUNDED);
    }

    function test_missing_allowance_leaves_nothing_behind() public {
        vm.prank(PAYER);
        token.approve(address(escrow), AMOUNT - 1);
        JobEscrow.Quote memory quote = _quote();
        bytes memory signature = _sign(SIGNER_KEY, quote);
        bytes32 before = _snapshot(ID, bytes32(0));
        vm.prank(PAYER);
        vm.expectRevert();
        escrow.fund(quote, signature);
        assertEq(_snapshot(ID, bytes32(0)), before, "state");
    }
}

/// One escrow, funded in `setUp`, for the calls that act on it.
abstract contract FundedEscrowFixture is EscrowFixture {
    bytes32 internal constant ACTION = keccak256("action-1");
    bytes32 internal constant OTHER_ACTION = keccak256("action-2");
    uint8 internal constant PAY = 1;
    uint8 internal constant REFUND = 2;

    event EscrowBound(bytes32 indexed escrowId, bytes32 indexed actionId, bytes32 actionDigest);
    event EscrowPaid(
        bytes32 indexed escrowId, address indexed payee, uint256 amount, bytes32 indexed actionId, bytes32 actionDigest
    );
    event EscrowRefunded(
        bytes32 indexed escrowId, address indexed payer, uint256 amount, bytes32 indexed actionId, bytes32 actionDigest
    );
    event EscrowReclaimed(bytes32 indexed escrowId, address indexed payer, uint256 amount);

    function setUp() public virtual override {
        super.setUp();
        _fund(_quote());
    }

    function _expiresAt() internal pure returns (uint256) {
        return START + 1800;
    }

    function _bind(bytes32 escrowId, bytes32 actionId) internal {
        vm.prank(BINDER);
        escrow.bind(escrowId, actionId);
    }

    function _settle(bytes32 escrowId, uint8 decision, bytes32 actionId) internal {
        vm.prank(SETTLER);
        escrow.settle(escrowId, decision, actionId);
    }

    /// A second funded escrow with its own ID.
    function _fundSecond() internal returns (bytes32 escrowId) {
        JobEscrow.Quote memory quote = _quote();
        escrowId = quote.escrowId = keccak256("escrow-2");
        quote.amount = 10e18;
        _fund(quote);
    }

    function _bindRefused(address caller, bytes32 escrowId, bytes32 actionId, bytes memory error_) internal {
        bytes32 before = _snapshot(escrowId, actionId);
        vm.prank(caller);
        vm.expectRevert(error_);
        escrow.bind(escrowId, actionId);
        assertEq(_snapshot(escrowId, actionId), before, "a refused bind changed state");
    }

    function _settleRefused(address caller, bytes32 escrowId, uint8 decision, bytes32 actionId, bytes memory error_)
        internal
    {
        bytes32 before = _snapshot(escrowId, actionId);
        vm.prank(caller);
        vm.expectRevert(error_);
        escrow.settle(escrowId, decision, actionId);
        assertEq(_snapshot(escrowId, actionId), before, "a refused settle changed state");
    }

    function _reclaimRefused(address caller, bytes32 escrowId, bytes4 selector) internal {
        bytes32 before = _snapshot(escrowId, bytes32(0));
        vm.prank(caller);
        vm.expectRevert(selector);
        escrow.reclaimExpired(escrowId);
        assertEq(_snapshot(escrowId, bytes32(0)), before, "a refused reclaim changed state");
    }

    function _error(bytes4 selector) internal pure returns (bytes memory) {
        return abi.encodeWithSelector(selector);
    }
}

contract JobEscrowBindTest is FundedEscrowFixture {
    function test_bind_moves_to_bound_and_keeps_the_terms() public {
        bytes32 digest = keccak256(
            abi.encode(keccak256("FOXISM:ACTION:V1"), DEPLOYMENT, address(escrow), JobEscrow.bind.selector, ID)
        );
        vm.expectEmit(address(escrow));
        emit EscrowBound(ID, ACTION, digest);
        _bind(ID, ACTION);
        _assertState(ID, JobEscrow.EscrowState.BOUND);
        assertEq(escrow.actionDigestOf(ACTION), digest, "digest");
        assertEq(escrow.totalHeld(), AMOUNT, "held");
        assertEq(token.balanceOf(address(escrow)), AMOUNT, "balance");
        assertEq(escrow.getEscrow(ID).amount, AMOUNT, "amount");
    }

    function test_bind_needs_the_binder_role() public {
        _bindRefused(SETTLER, ID, ACTION, _unauthorized(SETTLER, escrow.BINDER_ROLE()));
    }

    function test_bind_refuses_a_zero_action_id() public {
        _bindRefused(BINDER, ID, bytes32(0), _error(JobEscrow.ZeroValue.selector));
    }

    function test_bind_refuses_a_used_action_id_first() public {
        bytes32 second = _fundSecond();
        _bind(ID, ACTION);
        _bindRefused(BINDER, second, ACTION, _error(JobEscrow.ActionIdUsed.selector));
        // the used ID wins over the state of the escrow
        _bindRefused(BINDER, ID, ACTION, _error(JobEscrow.ActionIdUsed.selector));
    }

    function test_bind_is_paused() public {
        vm.prank(PAUSER);
        escrow.pauseFunding();
        _bindRefused(BINDER, ID, ACTION, _error(JobEscrow.FundingIsPaused.selector));
    }

    function test_bind_needs_a_funded_escrow() public {
        _bindRefused(BINDER, keccak256("unused"), ACTION, _error(JobEscrow.WrongEscrowState.selector));
        _bind(ID, ACTION);
        _bindRefused(BINDER, ID, OTHER_ACTION, _error(JobEscrow.WrongEscrowState.selector));
    }

    function test_bind_expiry_boundary() public {
        vm.warp(_expiresAt());
        _bindRefused(BINDER, ID, ACTION, _error(JobEscrow.QuoteExpired.selector));
        vm.warp(_expiresAt() - 1);
        _bind(ID, ACTION);
        _assertState(ID, JobEscrow.EscrowState.BOUND);
    }

    function test_bind_checks_the_registry_again() public {
        vm.prank(REGISTRAR);
        registry.updateProvider(REF, STRANGER, 1, _registryAction());
        _bindRefused(BINDER, ID, ACTION, _error(JobEscrow.ProviderMismatch.selector));
    }

    function test_bind_refuses_an_inactive_provider() public {
        vm.prank(REGISTRAR);
        registry.deactivateProvider(REF, 1, _registryAction());
        _bindRefused(BINDER, ID, ACTION, _error(JobEscrow.ProviderMismatch.selector));
    }
}

contract JobEscrowSettleTest is FundedEscrowFixture {
    function setUp() public override {
        super.setUp();
        _bind(ID, ACTION);
    }

    function _settleDigest(bytes32 escrowId, uint8 decision) private view returns (bytes32) {
        return keccak256(
            abi.encode(
                keccak256("FOXISM:ACTION:V1"),
                DEPLOYMENT,
                address(escrow),
                JobEscrow.settle.selector,
                escrowId,
                decision
            )
        );
    }

    function test_pay_goes_to_the_stored_payee() public {
        bytes32 digest = _settleDigest(ID, PAY);
        vm.expectEmit(address(escrow));
        emit EscrowPaid(ID, PAYEE, AMOUNT, OTHER_ACTION, digest);
        _settle(ID, PAY, OTHER_ACTION);
        _assertState(ID, JobEscrow.EscrowState.PAID);
        assertEq(token.balanceOf(PAYEE), AMOUNT, "payee");
        assertEq(token.balanceOf(address(escrow)), 0, "escrow");
        assertEq(escrow.totalHeld(), 0, "held");
        assertEq(escrow.actionDigestOf(OTHER_ACTION), digest, "digest");
    }

    function test_refund_goes_to_the_stored_payer() public {
        bytes32 digest = _settleDigest(ID, REFUND);
        vm.expectEmit(address(escrow));
        emit EscrowRefunded(ID, PAYER, AMOUNT, OTHER_ACTION, digest);
        _settle(ID, REFUND, OTHER_ACTION);
        _assertState(ID, JobEscrow.EscrowState.REFUNDED);
        assertEq(token.balanceOf(PAYER), CLAIM, "payer");
        assertEq(token.balanceOf(PAYEE), 0, "payee");
        assertEq(escrow.totalHeld(), 0, "held");
        assertEq(escrow.actionDigestOf(OTHER_ACTION), digest, "digest");
    }

    function test_settle_needs_the_settlement_role() public {
        _settleRefused(BINDER, ID, PAY, OTHER_ACTION, _unauthorized(BINDER, escrow.SETTLEMENT_ROLE()));
        _settleRefused(GOVERNANCE, ID, PAY, OTHER_ACTION, _unauthorized(GOVERNANCE, escrow.SETTLEMENT_ROLE()));
    }

    function test_settle_refuses_a_zero_action_id() public {
        _settleRefused(SETTLER, ID, PAY, bytes32(0), _error(JobEscrow.ZeroValue.selector));
    }

    function test_settle_refuses_the_action_id_of_the_bind() public {
        _settleRefused(SETTLER, ID, PAY, ACTION, _error(JobEscrow.ActionIdUsed.selector));
    }

    function test_settle_decision_codes() public {
        _settleRefused(SETTLER, ID, 0, OTHER_ACTION, _error(JobEscrow.InvalidDecision.selector));
        _settleRefused(SETTLER, ID, 3, OTHER_ACTION, _error(JobEscrow.InvalidDecision.selector));
        _settleRefused(SETTLER, ID, type(uint8).max, OTHER_ACTION, _error(JobEscrow.InvalidDecision.selector));
    }

    function test_settle_needs_a_bound_escrow() public {
        bytes32 second = _fundSecond();
        _settleRefused(SETTLER, second, PAY, OTHER_ACTION, _error(JobEscrow.WrongEscrowState.selector));
        _settleRefused(SETTLER, keccak256("unused"), PAY, OTHER_ACTION, _error(JobEscrow.WrongEscrowState.selector));
    }

    function test_an_escrow_settles_once() public {
        _fundSecond();
        _settle(ID, PAY, OTHER_ACTION);
        _settleRefused(SETTLER, ID, PAY, keccak256("a3"), _error(JobEscrow.WrongEscrowState.selector));
        _settleRefused(SETTLER, ID, REFUND, keccak256("a4"), _error(JobEscrow.WrongEscrowState.selector));
        _settleRefused(SETTLER, ID, PAY, OTHER_ACTION, _error(JobEscrow.ActionIdUsed.selector));
        _reclaimRefused(PAYER, ID, JobEscrow.WrongEscrowState.selector);
    }

    function test_settle_stays_open_while_paused_and_after_expiry() public {
        vm.prank(PAUSER);
        escrow.pauseFunding();
        vm.warp(_expiresAt() + 365 days);
        _settle(ID, PAY, OTHER_ACTION);
        _assertState(ID, JobEscrow.EscrowState.PAID);
    }

    /// A registry change neither retargets nor blocks a bound escrow (INV-12).
    function test_settle_does_not_depend_on_the_registry() public {
        vm.prank(REGISTRAR);
        registry.updateProvider(REF, STRANGER, 1, _registryAction());
        vm.prank(REGISTRAR);
        registry.deactivateProvider(REF, 2, _registryAction());
        _settle(ID, PAY, OTHER_ACTION);
        assertEq(token.balanceOf(PAYEE), AMOUNT, "stored payee");
        assertEq(token.balanceOf(STRANGER), 0, "new wallet");
    }

    function test_a_bound_escrow_cannot_be_reclaimed() public {
        vm.warp(_expiresAt() + 365 days);
        _reclaimRefused(PAYER, ID, JobEscrow.WrongEscrowState.selector);
    }
}

contract JobEscrowReclaimTest is FundedEscrowFixture {
    function test_reclaim_returns_the_deposit_to_the_payer() public {
        vm.warp(_expiresAt());
        vm.expectEmit(address(escrow));
        emit EscrowReclaimed(ID, PAYER, AMOUNT);
        vm.prank(PAYER);
        escrow.reclaimExpired(ID);
        _assertState(ID, JobEscrow.EscrowState.REFUNDED);
        assertEq(token.balanceOf(PAYER), CLAIM, "payer");
        assertEq(escrow.totalHeld(), 0, "held");
    }

    function test_reclaim_expiry_boundary() public {
        vm.warp(_expiresAt() - 1);
        _reclaimRefused(PAYER, ID, JobEscrow.NotYetExpired.selector);
    }

    function test_only_the_stored_payer_reclaims() public {
        vm.warp(_expiresAt());
        _reclaimRefused(STRANGER, ID, JobEscrow.PayerMismatch.selector);
        _reclaimRefused(GOVERNANCE, ID, JobEscrow.PayerMismatch.selector);
        _reclaimRefused(SETTLER, ID, JobEscrow.PayerMismatch.selector);
        _reclaimRefused(PAYER, keccak256("unused"), JobEscrow.PayerMismatch.selector);
    }

    function test_reclaim_happens_once() public {
        _fundSecond();
        vm.warp(_expiresAt());
        vm.prank(PAYER);
        escrow.reclaimExpired(ID);
        _reclaimRefused(PAYER, ID, JobEscrow.WrongEscrowState.selector);
    }

    function test_reclaim_stays_open_while_paused_and_without_the_provider() public {
        vm.prank(PAUSER);
        escrow.pauseFunding();
        vm.prank(REGISTRAR);
        registry.deactivateProvider(REF, 1, _registryAction());
        vm.warp(_expiresAt());
        vm.prank(PAYER);
        escrow.reclaimExpired(ID);
        _assertState(ID, JobEscrow.EscrowState.REFUNDED);
    }

    /// A reclaimed ID stays used.
    function test_a_reclaimed_id_is_never_funded_again() public {
        vm.warp(_expiresAt());
        vm.prank(PAYER);
        escrow.reclaimExpired(ID);
        JobEscrow.Quote memory quote = _quote();
        quote.expiresAt = uint64(block.timestamp + 60);
        _refused(quote, JobEscrow.EscrowAlreadyUsed.selector);
    }
}
