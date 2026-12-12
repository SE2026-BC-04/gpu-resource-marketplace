// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {GPURegistry} from "../src/GPURegistry.sol";
import {GPURegistryFixture} from "./GPURegistry.t.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// Calls every write function with small pools of refs and action IDs and checks each result against a model.
contract RegistryHandler is BaseTest {
    struct Model {
        address wallet;
        uint64 version;
        bool active;
    }

    GPURegistry internal immutable registry;
    address internal immutable registrar;
    uint256 internal constant REFS = 4;
    uint256 internal constant IDS = 40;

    mapping(bytes32 ref => Model) public model;
    mapping(bytes32 actionId => bytes32 digest) public firstDigest;
    bytes32[] public used;

    constructor(GPURegistry registry_, address registrar_) {
        registry = registry_;
        registrar = registrar_;
    }

    function usedCount() external view returns (uint256) {
        return used.length;
    }

    function refAt(uint256 i) public pure returns (bytes32) {
        return keccak256(abi.encode("ref", i));
    }

    function register(uint256 refSeed, uint256 walletSeed, uint256 idSeed) external {
        (bytes32 ref, bytes32 actionId) = _pick(refSeed, idSeed);
        address wallet = _wallet(walletSeed);
        Model memory m = model[ref];
        bool ok = firstDigest[actionId] == bytes32(0) && m.version == 0;

        vm.prank(registrar);
        try registry.registerProvider(ref, wallet, actionId) {
            _accept(ok, actionId);
            model[ref] = Model(wallet, 1, true);
        } catch {
            _refuse(ok, actionId);
        }
    }

    function update(uint256 refSeed, uint256 walletSeed, uint256 idSeed, bool stale) external {
        (bytes32 ref, bytes32 actionId) = _pick(refSeed, idSeed);
        address wallet = _wallet(walletSeed);
        Model memory m = model[ref];
        uint64 expected = stale ? m.version + 1 : m.version;
        bool ok = firstDigest[actionId] == bytes32(0) && m.version != 0 && m.active && !stale;

        vm.prank(registrar);
        try registry.updateProvider(ref, wallet, expected, actionId) {
            _accept(ok, actionId);
            model[ref] = Model(wallet, m.version + 1, true);
        } catch {
            _refuse(ok, actionId);
        }
    }

    function deactivate(uint256 refSeed, uint256 idSeed, bool stale) external {
        (bytes32 ref, bytes32 actionId) = _pick(refSeed, idSeed);
        Model memory m = model[ref];
        uint64 expected = stale ? m.version + 1 : m.version;
        bool ok = firstDigest[actionId] == bytes32(0) && m.version != 0 && m.active && !stale;

        vm.prank(registrar);
        try registry.deactivateProvider(ref, expected, actionId) {
            _accept(ok, actionId);
            model[ref] = Model(m.wallet, m.version + 1, false);
        } catch {
            _refuse(ok, actionId);
        }
    }

    function reactivate(uint256 refSeed, uint256 walletSeed, uint256 idSeed, bool stale) external {
        (bytes32 ref, bytes32 actionId) = _pick(refSeed, idSeed);
        address wallet = _wallet(walletSeed);
        Model memory m = model[ref];
        uint64 expected = stale ? m.version + 1 : m.version;
        bool ok = firstDigest[actionId] == bytes32(0) && m.version != 0 && !m.active && !stale;

        vm.prank(registrar);
        try registry.reactivateProvider(ref, wallet, expected, actionId) {
            _accept(ok, actionId);
            model[ref] = Model(wallet, m.version + 1, true);
        } catch {
            _refuse(ok, actionId);
        }
    }

    function writeWithoutRole(address caller, uint256 refSeed, bytes32 actionId) external {
        if (caller == registrar) return;
        bytes32 ref = refAt(bound(refSeed, 0, REFS - 1));
        vm.prank(caller);
        try registry.registerProvider(ref, address(0xCAFE), actionId) {
            revert("unauthorized write");
        } catch {}
    }

    function _pick(uint256 refSeed, uint256 idSeed) internal pure returns (bytes32 ref, bytes32 actionId) {
        ref = refAt(bound(refSeed, 0, REFS - 1));
        actionId = keccak256(abi.encode("id", bound(idSeed, 0, IDS - 1)));
    }

    function _wallet(uint256 seed) internal pure returns (address) {
        return address(uint160(bound(seed, 1, 8)));
    }

    function _accept(bool expected, bytes32 actionId) internal {
        require(expected, "accepted a call the model refuses");
        firstDigest[actionId] = registry.actionDigestOf(actionId);
        require(firstDigest[actionId] != bytes32(0), "no digest stored");
        used.push(actionId);
    }

    function _refuse(bool expected, bytes32 actionId) internal view {
        require(!expected, "refused a call the model accepts");
        require(registry.actionDigestOf(actionId) == firstDigest[actionId], "reverted call changed a digest");
    }
}

contract GPURegistryInvariantTest is GPURegistryFixture {
    RegistryHandler internal handler;

    function setUp() public override {
        super.setUp();
        handler = new RegistryHandler(registry, REGISTRAR);
    }

    function targetContracts() public view returns (address[] memory targets) {
        targets = new address[](1);
        targets[0] = address(handler);
    }

    /// INV-14: one registration per ref; the version only goes up, one step per accepted call.
    function invariant_records_match_model() public view {
        for (uint256 i = 0; i < 4; i++) {
            bytes32 ref = handler.refAt(i);
            (address wallet, uint64 version, bool active) = handler.model(ref);
            _expectRecord(ref, wallet, version, active);
        }
    }

    function invariant_versions_add_up_to_accepted_calls() public view {
        uint256 total;
        for (uint256 i = 0; i < 4; i++) {
            (, uint64 version,) = registry.getProvider(handler.refAt(i));
            total += version;
        }
        assertEq(total, handler.usedCount(), "a version moved without an accepted call");
    }

    /// INV-15
    function invariant_stored_digest_never_changes() public view {
        for (uint256 i = 0; i < handler.usedCount(); i++) {
            bytes32 actionId = handler.used(i);
            assertEq(registry.actionDigestOf(actionId), handler.firstDigest(actionId), "digest changed");
        }
    }

    function invariant_deploymentId_is_constant() public view {
        assertEq(registry.deploymentId(), TEST_DEPLOYMENT_ID, "deploymentId");
    }
}
