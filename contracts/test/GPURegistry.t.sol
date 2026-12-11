// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {IAccessControl} from "@openzeppelin/contracts/access/IAccessControl.sol";
import {
    IAccessControlDefaultAdminRules
} from "@openzeppelin/contracts/access/extensions/IAccessControlDefaultAdminRules.sol";

import {GPURegistry} from "../src/GPURegistry.sol";
import {BaseTest} from "./utils/BaseTest.sol";

abstract contract GPURegistryFixture is BaseTest {
    // TEST VALUES ONLY. None of these is a release parameter.
    bytes32 internal constant TEST_DEPLOYMENT_ID = keccak256("test deployment");
    uint48 internal constant TEST_ADMIN_DELAY = 1 days;

    address internal constant GOVERNANCE = address(0xA11CE);
    address internal constant REGISTRAR = address(0x2222A);
    address internal constant WALLET = address(0xCAFE);
    address internal constant WALLET_2 = address(0xF00D);
    address internal constant STRANGER = address(0xBAD);
    bytes32 internal constant REF = keccak256("provider-ref");

    GPURegistry internal registry;
    bytes32 internal registrarRole;

    function setUp() public virtual {
        registry = new GPURegistry(TEST_DEPLOYMENT_ID, TEST_ADMIN_DELAY, GOVERNANCE);
        registrarRole = registry.REGISTRAR_ROLE();
        vm.prank(GOVERNANCE);
        registry.grantRole(registrarRole, REGISTRAR);
    }

    /// SIGNING.md section 8, written out independently of the contract.
    function _digest(string memory signature, bytes memory arguments) internal view returns (bytes32) {
        return keccak256(
            bytes.concat(
                abi.encode(
                    keccak256("FOXISM:ACTION:V1"),
                    registry.deploymentId(),
                    address(registry),
                    bytes4(keccak256(bytes(signature)))
                ),
                arguments
            )
        );
    }

    function _register(bytes32 ref, address wallet, bytes32 actionId) internal {
        vm.prank(REGISTRAR);
        registry.registerProvider(ref, wallet, actionId);
    }

    function _update(bytes32 ref, address wallet, uint64 version, bytes32 actionId) internal {
        vm.prank(REGISTRAR);
        registry.updateProvider(ref, wallet, version, actionId);
    }

    function _deactivate(bytes32 ref, uint64 version, bytes32 actionId) internal {
        vm.prank(REGISTRAR);
        registry.deactivateProvider(ref, version, actionId);
    }

    function _reactivate(bytes32 ref, address wallet, uint64 version, bytes32 actionId) internal {
        vm.prank(REGISTRAR);
        registry.reactivateProvider(ref, wallet, version, actionId);
    }

    function _expectRecord(bytes32 ref, address wallet, uint64 version, bool active) internal view {
        (address w, uint64 v, bool a) = registry.getProvider(ref);
        assertEq(w, wallet, "wallet");
        assertEq(uint256(v), version, "version");
        assertTrue(a == active, "active");
    }
}

contract GPURegistryTest is GPURegistryFixture {
    function test_constructor_configuration() public view {
        assertEq(registry.deploymentId(), TEST_DEPLOYMENT_ID, "deploymentId");
        assertEq(registry.defaultAdmin(), GOVERNANCE, "governance");
        assertEq(uint256(registry.defaultAdminDelay()), TEST_ADMIN_DELAY, "delay");
        assertEq(registrarRole, keccak256("REGISTRAR_ROLE"), "role id");
        assertEq(registry.getRoleAdmin(registrarRole), bytes32(0), "role admin");
        assertTrue(!registry.hasRole(registrarRole, GOVERNANCE), "governance holds no service role");
        assertTrue(!registry.hasRole(bytes32(0), address(this)), "deployer holds no role");
    }

    function test_constructor_refuses_zero_values() public {
        vm.expectRevert(GPURegistry.ZeroValue.selector);
        new GPURegistry(bytes32(0), TEST_ADMIN_DELAY, GOVERNANCE);
        vm.expectRevert(
            abi.encodeWithSelector(
                IAccessControlDefaultAdminRules.AccessControlInvalidDefaultAdmin.selector, address(0)
            )
        );
        new GPURegistry(TEST_DEPLOYMENT_ID, TEST_ADMIN_DELAY, address(0));
    }

    function test_unknown_record_does_not_revert() public view {
        _expectRecord(keccak256("never"), address(0), 0, false);
        assertEq(registry.actionDigestOf(keccak256("never")), bytes32(0), "digest");
    }

    function test_register_starts_at_version_1() public {
        bytes32 id = keccak256("a1");
        bytes32 expected = _digest("registerProvider(bytes32,address,bytes32)", abi.encode(REF, WALLET));
        vm.expectEmit(address(registry));
        emit GPURegistry.ProviderRegistered(REF, WALLET, 1, id, expected);
        _register(REF, WALLET, id);
        _expectRecord(REF, WALLET, 1, true);
        assertEq(registry.actionDigestOf(id), expected, "digest");
    }

    function test_update_changes_wallet_and_increments_version() public {
        _register(REF, WALLET, keccak256("a1"));
        bytes32 id = keccak256("a2");
        bytes32 expected =
            _digest("updateProvider(bytes32,address,uint64,bytes32)", abi.encode(REF, WALLET_2, uint64(1)));
        vm.expectEmit(address(registry));
        emit GPURegistry.ProviderUpdated(REF, WALLET_2, 2, id, expected);
        _update(REF, WALLET_2, 1, id);
        _expectRecord(REF, WALLET_2, 2, true);
        assertEq(registry.actionDigestOf(id), expected, "digest");
    }

    /// CONTRACTS.md section 4 says "inactive, version + 1": the stored wallet is left as it was.
    function test_deactivate_keeps_wallet_and_increments_version() public {
        _register(REF, WALLET, keccak256("a1"));
        bytes32 id = keccak256("a2");
        bytes32 expected = _digest("deactivateProvider(bytes32,uint64,bytes32)", abi.encode(REF, uint64(1)));
        vm.expectEmit(address(registry));
        emit GPURegistry.ProviderDeactivated(REF, 2, id, expected);
        _deactivate(REF, 1, id);
        _expectRecord(REF, WALLET, 2, false);
        assertEq(registry.actionDigestOf(id), expected, "digest");
    }

    function test_reactivate_is_explicit_and_increments_version() public {
        _register(REF, WALLET, keccak256("a1"));
        _deactivate(REF, 1, keccak256("a2"));
        bytes32 id = keccak256("a3");
        bytes32 expected =
            _digest("reactivateProvider(bytes32,address,uint64,bytes32)", abi.encode(REF, WALLET_2, uint64(2)));
        vm.expectEmit(address(registry));
        emit GPURegistry.ProviderReactivated(REF, WALLET_2, 3, id, expected);
        _reactivate(REF, WALLET_2, 2, id);
        _expectRecord(REF, WALLET_2, 3, true);
        assertEq(registry.actionDigestOf(id), expected, "digest");
    }

    function test_register_never_twice() public {
        _register(REF, WALLET, keccak256("a1"));
        vm.expectRevert(GPURegistry.ProviderExists.selector);
        _register(REF, WALLET_2, keccak256("a2"));
        _deactivate(REF, 1, keccak256("a3"));
        vm.expectRevert(GPURegistry.ProviderExists.selector);
        _register(REF, WALLET_2, keccak256("a4"));
        _expectRecord(REF, WALLET, 2, false);
    }

    function test_unknown_ref_cannot_be_changed() public {
        vm.expectRevert(GPURegistry.ProviderUnknown.selector);
        _update(REF, WALLET, 0, keccak256("a1"));
        vm.expectRevert(GPURegistry.ProviderUnknown.selector);
        _deactivate(REF, 0, keccak256("a1"));
        vm.expectRevert(GPURegistry.ProviderUnknown.selector);
        _reactivate(REF, WALLET, 0, keccak256("a1"));
    }

    function test_inactive_record_only_comes_back_through_reactivate() public {
        _register(REF, WALLET, keccak256("a1"));
        _deactivate(REF, 1, keccak256("a2"));
        vm.expectRevert(GPURegistry.ProviderInactive.selector);
        _update(REF, WALLET_2, 2, keccak256("a3"));
        vm.expectRevert(GPURegistry.ProviderInactive.selector);
        _deactivate(REF, 2, keccak256("a3"));
    }

    function test_active_record_cannot_be_reactivated() public {
        _register(REF, WALLET, keccak256("a1"));
        vm.expectRevert(GPURegistry.ProviderAlreadyActive.selector);
        _reactivate(REF, WALLET_2, 1, keccak256("a2"));
    }

    function test_stale_version_is_refused() public {
        _register(REF, WALLET, keccak256("a1"));
        vm.expectRevert(GPURegistry.StaleProviderVersion.selector);
        _update(REF, WALLET_2, 2, keccak256("a2"));
        vm.expectRevert(GPURegistry.StaleProviderVersion.selector);
        _deactivate(REF, 0, keccak256("a2"));
        _deactivate(REF, 1, keccak256("a2"));
        vm.expectRevert(GPURegistry.StaleProviderVersion.selector);
        _reactivate(REF, WALLET_2, 1, keccak256("a3"));
    }

    function test_zero_values_are_refused() public {
        vm.expectRevert(GPURegistry.ZeroValue.selector);
        _register(REF, WALLET, bytes32(0));
        vm.expectRevert(GPURegistry.ZeroValue.selector);
        _register(bytes32(0), WALLET, keccak256("a1"));
        vm.expectRevert(GPURegistry.ZeroValue.selector);
        _register(REF, address(0), keccak256("a1"));

        _register(REF, WALLET, keccak256("a1"));
        vm.expectRevert(GPURegistry.ZeroValue.selector);
        _update(REF, address(0), 1, keccak256("a2"));
        vm.expectRevert(GPURegistry.ZeroValue.selector);
        _update(REF, WALLET_2, 1, bytes32(0));
        vm.expectRevert(GPURegistry.ZeroValue.selector);
        _deactivate(REF, 1, bytes32(0));

        _deactivate(REF, 1, keccak256("a2"));
        vm.expectRevert(GPURegistry.ZeroValue.selector);
        _reactivate(REF, address(0), 2, keccak256("a3"));
        vm.expectRevert(GPURegistry.ZeroValue.selector);
        _reactivate(REF, WALLET_2, 2, bytes32(0));
    }

    /// INV-15: a used action ID is refused by every function, before any other condition is looked at.
    function test_used_action_id_is_refused_by_every_function() public {
        bytes32 id = keccak256("a1");
        _register(REF, WALLET, id);
        bytes32 digest = registry.actionDigestOf(id);

        vm.expectRevert(GPURegistry.ActionIdUsed.selector);
        _register(REF, WALLET, id);
        vm.expectRevert(GPURegistry.ActionIdUsed.selector);
        _register(keccak256("other"), WALLET, id);
        vm.expectRevert(GPURegistry.ActionIdUsed.selector);
        _update(REF, WALLET_2, 1, id);
        vm.expectRevert(GPURegistry.ActionIdUsed.selector);
        _deactivate(REF, 1, id);
        vm.expectRevert(GPURegistry.ActionIdUsed.selector);
        _reactivate(REF, address(0), 9, id);

        assertEq(registry.actionDigestOf(id), digest, "digest unchanged");
        _expectRecord(REF, WALLET, 1, true);
    }

    function test_reverted_call_consumes_nothing() public {
        _register(REF, WALLET, keccak256("a1"));
        bytes32 id = keccak256("a2");
        vm.expectRevert(GPURegistry.StaleProviderVersion.selector);
        _update(REF, WALLET_2, 7, id);
        assertEq(registry.actionDigestOf(id), bytes32(0), "not consumed");
        _update(REF, WALLET_2, 1, id);
    }

    function test_only_registrar_can_write() public {
        _register(REF, WALLET, keccak256("a1"));
        address[3] memory others = [GOVERNANCE, STRANGER, address(this)];
        for (uint256 i = 0; i < others.length; i++) {
            bytes memory denied = abi.encodeWithSelector(
                IAccessControl.AccessControlUnauthorizedAccount.selector, others[i], registrarRole
            );
            vm.expectRevert(denied);
            vm.prank(others[i]);
            registry.registerProvider(keccak256("r"), WALLET, keccak256("b"));
            vm.expectRevert(denied);
            vm.prank(others[i]);
            registry.updateProvider(REF, WALLET_2, 1, keccak256("b"));
            vm.expectRevert(denied);
            vm.prank(others[i]);
            registry.deactivateProvider(REF, 1, keccak256("b"));
            vm.expectRevert(denied);
            vm.prank(others[i]);
            registry.reactivateProvider(REF, WALLET_2, 1, keccak256("b"));
        }
        assertEq(registry.actionDigestOf(keccak256("b")), bytes32(0), "not consumed");
        _expectRecord(REF, WALLET, 1, true);
    }

    function test_revoke_is_immediate() public {
        vm.prank(GOVERNANCE);
        registry.revokeRole(registrarRole, REGISTRAR);
        vm.expectRevert(
            abi.encodeWithSelector(IAccessControl.AccessControlUnauthorizedAccount.selector, REGISTRAR, registrarRole)
        );
        _register(REF, WALLET, keccak256("a1"));
    }

    function test_default_admin_cannot_be_granted_directly() public {
        vm.expectRevert(IAccessControlDefaultAdminRules.AccessControlEnforcedDefaultAdminRules.selector);
        vm.prank(GOVERNANCE);
        registry.grantRole(bytes32(0), STRANGER);
    }

    function testFuzz_register_binds_arguments(bytes32 ref, address wallet, bytes32 actionId) public {
        if (ref == bytes32(0) || wallet == address(0) || actionId == bytes32(0)) return;
        _register(ref, wallet, actionId);
        _expectRecord(ref, wallet, 1, true);
        assertEq(
            registry.actionDigestOf(actionId),
            _digest("registerProvider(bytes32,address,bytes32)", abi.encode(ref, wallet)),
            "digest"
        );
    }

    function testFuzz_wrong_expected_version_is_refused(uint64 expectedVersion) public {
        _register(REF, WALLET, keccak256("a1"));
        if (expectedVersion == 1) return;
        vm.expectRevert(GPURegistry.StaleProviderVersion.selector);
        _update(REF, WALLET_2, expectedVersion, keccak256("a2"));
    }

    function testFuzz_unknown_record(bytes32 ref) public view {
        _expectRecord(ref, address(0), 0, false);
    }

    function testFuzz_unauthorized_caller_has_no_effect(address caller) public {
        if (caller == REGISTRAR) return;
        vm.expectRevert(
            abi.encodeWithSelector(IAccessControl.AccessControlUnauthorizedAccount.selector, caller, registrarRole)
        );
        vm.prank(caller);
        registry.registerProvider(REF, WALLET, keccak256("a1"));
        _expectRecord(REF, address(0), 0, false);
    }
}
