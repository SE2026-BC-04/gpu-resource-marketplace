// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {IAccessControl} from "@openzeppelin/contracts/access/IAccessControl.sol";
import {ComputeToken} from "../src/ComputeToken.sol";
import {GPURegistry} from "../src/GPURegistry.sol";
import {JobEscrow} from "../src/JobEscrow.sol";
import {ResultAnchor} from "../src/ResultAnchor.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// C05B: the calldata of the nine positive signed-transaction cases of PR #294 (PV-001..PV-009), executed on the
/// real contracts. `fixtures/signed-tx/positive_cases.json` is a byte copy of
/// `docs/architecture/phases/phase3-mvp/c-preflight/signed-tx-vectors/positive_cases.json` (fs_permissions allow only
/// `./test/fixtures`). The four contracts are built at the pinned addresses with the pinned deployment ID and chain,
/// and each call is sent by the pinned role holder of its lane. The transaction envelope (RLP, signature, gas) is not
/// executed here: that is the relay validator's part. Every value is a test value.
contract PreflightSignedTxCalldataTest is BaseTest {
    address internal constant GOVERNANCE = address(0xA11CE);
    address internal constant STRANGER = address(0xBAD);
    uint256 internal constant QUOTE_KEY = uint256(keccak256("preflight signed tx quote signer"));
    uint256 internal constant AMOUNT = 1e18;

    string internal json;
    ComputeToken internal token;
    GPURegistry internal registry;
    JobEscrow internal escrow;
    ResultAnchor internal anchor;
    bytes32 internal deploymentId;
    uint256 private _ids;

    function setUp() public {
        json = vm.readFile("test/fixtures/signed-tx/positive_cases.json");
        vm.chainId(vm.parseJsonUint(json, ".cases[0].pin.chainId"));
        deploymentId = vm.parseJsonBytes32(json, ".cases[0].pin.deploymentId");
        // The claim epoch of PV-001 is 21915; its day ends at the claim expiry.
        vm.warp(21915 days + 100);

        address tokenAt = vm.parseJsonAddress(json, ".cases[0].pin.contracts.ComputeToken");
        address registryAt = vm.parseJsonAddress(json, ".cases[0].pin.contracts.GPURegistry");
        address escrowAt = vm.parseJsonAddress(json, ".cases[0].pin.contracts.JobEscrow");
        address anchorAt = vm.parseJsonAddress(json, ".cases[0].pin.contracts.ResultAnchor");
        _deployAt(
            tokenAt,
            abi.encodePacked(
                type(ComputeToken).creationCode,
                abi.encode(
                    "Test Credit (test only)",
                    "TFXTC",
                    uint8(18),
                    1_000e18,
                    100e18,
                    300e18,
                    deploymentId,
                    uint48(1 days),
                    GOVERNANCE
                )
            )
        );
        _deployAt(
            registryAt,
            abi.encodePacked(type(GPURegistry).creationCode, abi.encode(deploymentId, uint48(1 days), GOVERNANCE))
        );
        _deployAt(
            escrowAt,
            abi.encodePacked(
                type(JobEscrow).creationCode,
                abi.encode(tokenAt, registryAt, deploymentId, uint64(3600), uint48(1 days), GOVERNANCE)
            )
        );
        _deployAt(
            anchorAt,
            abi.encodePacked(type(ResultAnchor).creationCode, abi.encode(deploymentId, uint48(1 days), GOVERNANCE))
        );
        token = ComputeToken(tokenAt);
        registry = GPURegistry(registryAt);
        escrow = JobEscrow(escrowAt);
        anchor = ResultAnchor(anchorAt);

        _grant(tokenAt, token.FAUCET_MINTER_ROLE(), _holder("FAUCET_MINTER"));
        _grant(registryAt, registry.REGISTRAR_ROLE(), _holder("REGISTRAR"));
        _grant(escrowAt, escrow.BINDER_ROLE(), _holder("BINDER"));
        _grant(escrowAt, escrow.SETTLEMENT_ROLE(), _holder("SETTLEMENT"));
        _grant(escrowAt, escrow.QUOTE_SIGNER_ROLE(), vm.addr(QUOTE_KEY));
        _grant(anchorAt, anchor.ANCHOR_PUBLISHER_ROLE(), _holder("ANCHOR_PUBLISHER"));
    }

    // ---- structure of the fixture ----

    /// The nine cases are the ones this file runs: one per kind, SETTLE with decision 1 and 2.
    function test_fixture_holds_the_nine_positive_cases() public view {
        for (uint256 i = 0; i < 9; i++) {
            string memory at = _at(i);
            assertEq(
                vm.parseJsonString(json, string.concat(at, ".id")), string.concat("PV-00", vm.toString(i + 1)), "id"
            );
            bytes memory data = _calldata(at);
            // calldata is the selector followed by static 32-byte words
            assertTrue(data.length > 4 && (data.length - 4) % 32 == 0, "calldata is selector plus words");
        }
    }

    // ---- one test per positive case ----

    function test_PV001_mint_claim() public {
        string memory at = _at(0);
        bytes memory data = _calldata(at);
        address recipient = vm.parseJsonAddress(json, string.concat(at, ".arguments.recipient"));
        bytes32 claimId = vm.parseJsonBytes32(json, string.concat(at, ".arguments.claimId"));
        uint64 epoch = uint64(vm.parseJsonUint(json, string.concat(at, ".arguments.claimEpoch")));
        uint64 expiresAt = uint64(vm.parseJsonUint(json, string.concat(at, ".arguments.expiresAt")));
        assertTrue(
            keccak256(data)
                == keccak256(abi.encodeWithSelector(token.mintClaim.selector, claimId, recipient, epoch, expiresAt)),
            "calldata re-encodes from the arguments"
        );

        _refusedForOtherLanes(at, address(token), token.FAUCET_MINTER_ROLE(), data);
        _send(at, address(token), data);
        assertEq(token.actionDigestOf(claimId), _expectedDigest(at), "PV-001 digest");
        assertEq(token.balanceOf(recipient), token.claimAmount(), "PV-001 minted");
        assertTrue(token.isClaimMinted(claimId), "PV-001 minted flag");
        _replayRefused(at, address(token), data, ComputeToken.ClaimAlreadyMinted.selector);
    }

    function test_PV002_register_provider() public {
        string memory at = _at(1);
        bytes memory data = _calldata(at);
        (bytes32 ref, address wallet, bytes32 actionId) = _providerArguments(at);
        assertTrue(
            keccak256(data)
                == keccak256(abi.encodeWithSelector(registry.registerProvider.selector, ref, wallet, actionId)),
            "calldata re-encodes from the arguments"
        );

        _refusedForOtherLanes(at, address(registry), registry.REGISTRAR_ROLE(), data);
        _send(at, address(registry), data);
        assertEq(registry.actionDigestOf(actionId), _expectedDigest(at), "PV-002 digest");
        (address stored, uint64 version, bool active) = registry.getProvider(ref);
        assertEq(stored, wallet, "PV-002 wallet");
        assertEq(uint256(version), 1, "PV-002 version");
        assertTrue(active, "PV-002 active");
        _replayRefused(at, address(registry), data, GPURegistry.ActionIdUsed.selector);
    }

    function test_PV003_update_provider() public {
        string memory at = _at(2);
        bytes memory data = _calldata(at);
        (bytes32 ref, address wallet, bytes32 actionId) = _providerArguments(at);
        uint64 expected = uint64(vm.parseJsonUint(json, string.concat(at, ".arguments.expectedVersion")));
        assertTrue(
            keccak256(data)
                == keccak256(abi.encodeWithSelector(registry.updateProvider.selector, ref, wallet, expected, actionId)),
            "calldata re-encodes from the arguments"
        );

        _providerAtVersion(ref, wallet, expected);
        _refusedForOtherLanes(at, address(registry), registry.REGISTRAR_ROLE(), data);
        _send(at, address(registry), data);
        assertEq(registry.actionDigestOf(actionId), _expectedDigest(at), "PV-003 digest");
        (, uint64 version, bool active) = registry.getProvider(ref);
        assertEq(uint256(version), uint256(expected) + 1, "PV-003 version");
        assertTrue(active, "PV-003 active");
        _replayRefused(at, address(registry), data, GPURegistry.ActionIdUsed.selector);
    }

    function test_PV004_deactivate_provider() public {
        string memory at = _at(3);
        bytes memory data = _calldata(at);
        bytes32 ref = vm.parseJsonBytes32(json, string.concat(at, ".arguments.ref"));
        bytes32 actionId = vm.parseJsonBytes32(json, string.concat(at, ".arguments.actionId"));
        uint64 expected = uint64(vm.parseJsonUint(json, string.concat(at, ".arguments.expectedVersion")));
        assertTrue(
            keccak256(data)
                == keccak256(abi.encodeWithSelector(registry.deactivateProvider.selector, ref, expected, actionId)),
            "calldata re-encodes from the arguments"
        );

        _providerAtVersion(ref, address(0xBEEF), expected);
        _refusedForOtherLanes(at, address(registry), registry.REGISTRAR_ROLE(), data);
        _send(at, address(registry), data);
        assertEq(registry.actionDigestOf(actionId), _expectedDigest(at), "PV-004 digest");
        (, uint64 version, bool active) = registry.getProvider(ref);
        assertTrue(!active, "PV-004 inactive");
        assertEq(uint256(version), uint256(expected) + 1, "PV-004 version");
        _replayRefused(at, address(registry), data, GPURegistry.ActionIdUsed.selector);
    }

    function test_PV005_reactivate_provider() public {
        string memory at = _at(4);
        bytes memory data = _calldata(at);
        (bytes32 ref, address wallet, bytes32 actionId) = _providerArguments(at);
        uint64 expected = uint64(vm.parseJsonUint(json, string.concat(at, ".arguments.expectedVersion")));
        assertTrue(
            keccak256(data)
                == keccak256(
                    abi.encodeWithSelector(registry.reactivateProvider.selector, ref, wallet, expected, actionId)
                ),
            "calldata re-encodes from the arguments"
        );

        // version 3 and inactive: register, update, deactivate at version 2
        _registrar(address(registry), abi.encodeWithSelector(registry.registerProvider.selector, ref, wallet, _next()));
        _registrar(address(registry), abi.encodeWithSelector(registry.updateProvider.selector, ref, wallet, 1, _next()));
        _registrar(address(registry), abi.encodeWithSelector(registry.deactivateProvider.selector, ref, 2, _next()));
        _refusedForOtherLanes(at, address(registry), registry.REGISTRAR_ROLE(), data);
        _send(at, address(registry), data);
        assertEq(registry.actionDigestOf(actionId), _expectedDigest(at), "PV-005 digest");
        (address stored, uint64 version, bool active) = registry.getProvider(ref);
        assertEq(stored, wallet, "PV-005 wallet");
        assertEq(uint256(version), uint256(expected) + 1, "PV-005 version");
        assertTrue(active, "PV-005 active");
        _replayRefused(at, address(registry), data, GPURegistry.ActionIdUsed.selector);
    }

    function test_PV006_bind() public {
        string memory at = _at(5);
        bytes memory data = _calldata(at);
        bytes32 escrowId = vm.parseJsonBytes32(json, string.concat(at, ".arguments.escrowId"));
        bytes32 actionId = vm.parseJsonBytes32(json, string.concat(at, ".arguments.actionId"));
        assertTrue(
            keccak256(data) == keccak256(abi.encodeWithSelector(escrow.bind.selector, escrowId, actionId)),
            "calldata re-encodes from the arguments"
        );

        address payer = _fund(escrowId, vm.parseJsonAddress(json, ".cases[4].arguments.wallet"));
        _refusedForOtherLanes(at, address(escrow), escrow.BINDER_ROLE(), data);
        _send(at, address(escrow), data);
        assertEq(escrow.actionDigestOf(actionId), _expectedDigest(at), "PV-006 digest");
        JobEscrow.Escrow memory e = escrow.getEscrow(escrowId);
        assertTrue(e.state == JobEscrow.EscrowState.BOUND, "PV-006 bound");
        assertEq(e.payer, payer, "PV-006 payer");
        assertEq(escrow.totalHeld(), AMOUNT, "PV-006 still held");
        _replayRefused(at, address(escrow), data, JobEscrow.ActionIdUsed.selector);
    }

    /// SETTLE, decision 1 (PAY): the stored payee is paid.
    function test_PV007_settle_pay() public {
        _settle(6, JobEscrow.EscrowState.PAID);
    }

    /// SETTLE, decision 2 (REFUND): the stored payer is refunded. PV-008 has no AD case; its digest is the
    /// fixture's own value, recomputed here from the contract.
    function test_PV008_settle_refund() public {
        _settle(7, JobEscrow.EscrowState.REFUNDED);
    }

    function test_PV009_publish() public {
        string memory at = _at(8);
        bytes memory data = _calldata(at);
        bytes32 anchorId = vm.parseJsonBytes32(json, string.concat(at, ".arguments.anchorId"));
        bytes32 commitment = vm.parseJsonBytes32(json, string.concat(at, ".arguments.commitment"));
        uint16 scheme = uint16(vm.parseJsonUint(json, string.concat(at, ".arguments.schemeVersion")));
        bytes32 actionId = vm.parseJsonBytes32(json, string.concat(at, ".arguments.actionId"));
        assertTrue(
            keccak256(data)
                == keccak256(abi.encodeWithSelector(anchor.publish.selector, anchorId, commitment, scheme, actionId)),
            "calldata re-encodes from the arguments"
        );

        _refusedForOtherLanes(at, address(anchor), anchor.ANCHOR_PUBLISHER_ROLE(), data);
        _send(at, address(anchor), data);
        assertEq(anchor.actionDigestOf(actionId), _expectedDigest(at), "PV-009 digest");
        (bytes32 storedCommitment, uint16 storedScheme) = anchor.getAnchor(anchorId);
        assertEq(storedCommitment, commitment, "PV-009 commitment");
        assertEq(uint256(storedScheme), uint256(scheme), "PV-009 scheme");
        _replayRefused(at, address(anchor), data, ResultAnchor.ActionIdUsed.selector);
    }

    // ---- SETTLE ----

    function _settle(uint256 index, JobEscrow.EscrowState terminal) private {
        string memory at = _at(index);
        bytes memory data = _calldata(at);
        bytes32 escrowId = vm.parseJsonBytes32(json, string.concat(at, ".arguments.escrowId"));
        uint8 decision = uint8(vm.parseJsonUint(json, string.concat(at, ".arguments.decision")));
        bytes32 actionId = vm.parseJsonBytes32(json, string.concat(at, ".arguments.actionId"));
        bool pay = terminal == JobEscrow.EscrowState.PAID;
        assertEq(uint256(decision), pay ? 1 : 2, "decision of the case");
        assertTrue(
            keccak256(data) == keccak256(abi.encodeWithSelector(escrow.settle.selector, escrowId, decision, actionId)),
            "calldata re-encodes from the arguments"
        );

        address payee = vm.parseJsonAddress(json, ".cases[4].arguments.wallet");
        address payer = _fund(escrowId, payee);
        _send(".cases[5]", address(escrow), _calldata(".cases[5]")); // PV-006 bind of the same escrow
        uint256 payeeBefore = token.balanceOf(payee);
        uint256 payerBefore = token.balanceOf(payer);

        _refusedForOtherLanes(at, address(escrow), escrow.SETTLEMENT_ROLE(), data);
        _send(at, address(escrow), data);
        assertEq(escrow.actionDigestOf(actionId), _expectedDigest(at), "settle digest");
        assertTrue(escrow.getEscrow(escrowId).state == terminal, "terminal state");
        assertEq(escrow.totalHeld(), 0, "nothing held");
        assertEq(token.balanceOf(payee), payeeBefore + (pay ? AMOUNT : 0), "payee balance");
        assertEq(token.balanceOf(payer), payerBefore + (pay ? 0 : AMOUNT), "payer balance");
        _replayRefused(at, address(escrow), data, JobEscrow.ActionIdUsed.selector);
        // the same escrow is terminal: another action ID for the same decision is refused
        bytes memory again = abi.encodeWithSelector(escrow.settle.selector, escrowId, decision, _next());
        vm.prank(_holder("SETTLEMENT"));
        vm.expectRevert(JobEscrow.WrongEscrowState.selector);
        (bool ok,) = address(escrow).call(again);
        ok;
    }

    // ---- helpers ----

    /// The pinned holder of the lane sends the stored calldata; the call must succeed.
    function _send(string memory at, address target, bytes memory data) private {
        address signer = vm.parseJsonAddress(json, string.concat(at, ".lane.signer"));
        assertEq(
            signer, _holder(vm.parseJsonString(json, string.concat(at, ".lane.role"))), "lane signer is the holder"
        );
        assertEq(target, vm.parseJsonAddress(json, string.concat(at, ".stored.deployment.contract")), "stored contract");
        vm.prank(signer);
        (bool ok,) = target.call(data);
        assertTrue(ok, "the stored calldata is accepted");
    }

    /// Negative role: a stranger and the holder of every other lane are refused with the role error, and nothing
    /// changes (the call is made and refused before the real send).
    function _refusedForOtherLanes(string memory at, address target, bytes32 role, bytes memory data) private {
        string memory own = vm.parseJsonString(json, string.concat(at, ".lane.role"));
        string[5] memory names = ["FAUCET_MINTER", "REGISTRAR", "BINDER", "SETTLEMENT", "ANCHOR_PUBLISHER"];
        address[6] memory callers;
        callers[0] = STRANGER;
        uint256 count = 1;
        for (uint256 i = 0; i < names.length; i++) {
            if (keccak256(bytes(names[i])) == keccak256(bytes(own))) continue;
            callers[count++] = _holder(names[i]);
        }
        for (uint256 i = 0; i < count; i++) {
            vm.prank(callers[i]);
            vm.expectRevert(
                abi.encodeWithSelector(IAccessControl.AccessControlUnauthorizedAccount.selector, callers[i], role)
            );
            (bool ok,) = target.call(data);
            ok;
        }
    }

    /// Replay: the same calldata from the same holder is refused with the contract's own error.
    function _replayRefused(string memory at, address target, bytes memory data, bytes4 error) private {
        vm.prank(vm.parseJsonAddress(json, string.concat(at, ".lane.signer")));
        vm.expectRevert(error);
        (bool ok,) = target.call(data);
        ok;
    }

    function _providerArguments(string memory at) private view returns (bytes32 ref, address wallet, bytes32 actionId) {
        ref = vm.parseJsonBytes32(json, string.concat(at, ".arguments.ref"));
        wallet = vm.parseJsonAddress(json, string.concat(at, ".arguments.wallet"));
        actionId = vm.parseJsonBytes32(json, string.concat(at, ".arguments.actionId"));
    }

    /// Registers `ref` and updates it until it is at `version` (active, same wallet).
    function _providerAtVersion(bytes32 ref, address wallet, uint64 version) private {
        _registrar(address(registry), abi.encodeWithSelector(registry.registerProvider.selector, ref, wallet, _next()));
        for (uint64 v = 1; v < version; v++) {
            _registrar(
                address(registry), abi.encodeWithSelector(registry.updateProvider.selector, ref, wallet, v, _next())
            );
        }
    }

    function _registrar(address target, bytes memory data) private {
        vm.prank(_holder("REGISTRAR"));
        (bool ok,) = target.call(data);
        assertTrue(ok, "setup call");
    }

    /// Funds `escrowId` for a fresh payer and the registered provider `payee`; returns the payer.
    function _fund(bytes32 escrowId, address payee) private returns (address payer) {
        payer = vm.addr(uint256(keccak256("preflight signed tx payer")));
        bytes32 ref = vm.parseJsonBytes32(json, ".cases[4].arguments.ref");
        _registrar(address(registry), abi.encodeWithSelector(registry.registerProvider.selector, ref, payee, _next()));
        uint64 epoch = uint64(block.timestamp / 1 days);
        vm.prank(_holder("FAUCET_MINTER"));
        token.mintClaim(_next(), payer, epoch, uint64((epoch + 1) * 1 days));
        vm.prank(payer);
        token.approve(address(escrow), AMOUNT);

        JobEscrow.Quote memory quote =
            JobEscrow.Quote(escrowId, payer, payee, AMOUNT, uint64(block.timestamp + 60), ref, 1, deploymentId);
        bytes memory signature = _signature(quote);
        vm.prank(payer);
        escrow.fund(quote, signature);
    }

    function _signature(JobEscrow.Quote memory quote) private view returns (bytes memory) {
        (, string memory name, string memory version, uint256 chain, address at,,) = escrow.eip712Domain();
        bytes32 domain = keccak256(
            abi.encode(
                keccak256("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"),
                keccak256(bytes(name)),
                keccak256(bytes(version)),
                chain,
                at
            )
        );
        bytes32 structHash = keccak256(abi.encode(escrow.quoteTypeHash(), quote));
        (uint8 v, bytes32 r, bytes32 s) = vm.sign(QUOTE_KEY, keccak256(abi.encodePacked(hex"1901", domain, structHash)));
        return abi.encodePacked(r, s, v);
    }

    function _holder(string memory role) private view returns (address) {
        return vm.parseJsonAddress(json, string.concat(".cases[0].pin.roleHolders.", role, ".holder"));
    }

    function _calldata(string memory at) private view returns (bytes memory) {
        return vm.parseJsonBytes(json, string.concat(at, ".stored.calldata"));
    }

    function _expectedDigest(string memory at) private view returns (bytes32) {
        return vm.parseJsonBytes32(json, string.concat(at, ".stored.expectedDigest"));
    }

    function _at(uint256 index) private pure returns (string memory) {
        return string.concat(".cases[", vm.toString(index), "]");
    }

    function _grant(address target, bytes32 role, address account) private {
        vm.prank(GOVERNANCE);
        ComputeToken(target).grantRole(role, account);
    }

    function _next() private returns (bytes32) {
        return keccak256(abi.encode("preflight-signed-tx", ++_ids));
    }

    /// Runs the constructor at `target`, so that its storage and `address(this)` are those of `target`.
    function _deployAt(address target, bytes memory initCode) private {
        vm.etch(target, initCode);
        (bool ok, bytes memory runtime) = target.call("");
        require(ok, "constructor failed");
        vm.etch(target, runtime);
    }

    function assertEq(string memory actual, string memory expected, string memory what) internal pure {
        require(keccak256(bytes(actual)) == keccak256(bytes(expected)), what);
    }
}
