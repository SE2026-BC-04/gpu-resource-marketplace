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

    /// Reverts when the call of `by` emits no matching event: `expectEmit` turns that call into a failure.
    function requirePauseEvent(address by, bool pause) external {
        require(msg.sender == address(this), "test only");
        vm.expectEmit(address(escrow));
        if (pause) emit FundingPaused(by);
        else emit FundingResumed(by);
        vm.prank(by);
        if (pause) escrow.pauseFunding();
        else escrow.resumeFunding();
    }

    function _emits(address by, bool pause) private returns (bool) {
        try this.requirePauseEvent(by, pause) {
            return true;
        } catch {
            return false;
        }
    }

    function test_repeated_pause_and_resume_succeed_without_an_event() public {
        assertTrue(!_emits(GOVERNANCE, false), "resume while not paused emits nothing");
        vm.prank(GOVERNANCE);
        escrow.resumeFunding();

        assertTrue(_emits(PAUSER, true), "control: the first pause emits");
        assertTrue(!_emits(PAUSER, true), "pause while paused emits nothing");
        vm.prank(PAUSER);
        escrow.pauseFunding();
        assertTrue(escrow.fundingPaused(), "still paused");
        assertTrue(_emits(GOVERNANCE, false), "control: the first resume emits");
    }

    /// Authorization is checked even when the call would change nothing.
    function test_pause_needs_the_role_also_as_a_no_op() public {
        for (uint256 i = 0; i < 2; i++) {
            vm.prank(GOVERNANCE);
            vm.expectRevert(_unauthorized(GOVERNANCE, escrow.PAUSER_ROLE()));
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
