// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {ResultAnchor} from "../src/ResultAnchor.sol";
import {ResultAnchorFixture} from "./ResultAnchor.t.sol";
import {BaseTest} from "./utils/BaseTest.sol";

/// Publishes with small pools of anchor IDs and action IDs, zero and unsupported values included, and tries role
/// changes without the admin. Each result is checked against a model.
contract AnchorHandler is BaseTest {
    struct Record {
        bytes32 commitment;
        uint16 schemeVersion;
    }

    ResultAnchor internal immutable anchor;
    address internal immutable publisher;
    uint256 internal constant ANCHORS = 6;
    uint256 internal constant IDS = 40;

    mapping(bytes32 anchorId => Record) public model;
    mapping(bytes32 actionId => bytes32 digest) public firstDigest;
    bytes32[] public used;
    address[] public outsiders;

    constructor(ResultAnchor anchor_, address publisher_) {
        anchor = anchor_;
        publisher = publisher_;
    }

    function usedCount() external view returns (uint256) {
        return used.length;
    }

    function outsiderCount() external view returns (uint256) {
        return outsiders.length;
    }

    function anchorAt(uint256 i) public pure returns (bytes32) {
        return i == 0 ? bytes32(0) : keccak256(abi.encode("anchor", i));
    }

    function publish(uint256 anchorSeed, uint256 commitmentSeed, uint256 schemeSeed, uint256 idSeed) external {
        bytes32 anchorId = anchorAt(bound(anchorSeed, 0, ANCHORS));
        bytes32 commitment = bytes32(bound(commitmentSeed, 0, 4));
        uint16 schemeVersion = schemeSeed % 4 == 0 ? uint16(schemeSeed >> 8) : 1;
        uint256 i = bound(idSeed, 0, IDS);
        bytes32 actionId = i == 0 ? bytes32(0) : keccak256(abi.encode("id", i));

        bool ok = actionId != bytes32(0) && firstDigest[actionId] == bytes32(0) && anchorId != bytes32(0)
            && commitment != bytes32(0) && schemeVersion == 1 && model[anchorId].commitment == bytes32(0);

        vm.prank(publisher);
        try anchor.publish(anchorId, commitment, schemeVersion, actionId) {
            require(ok, "accepted a call the model refuses");
            bytes32 expected = keccak256(
                abi.encode(
                    keccak256("FOXISM:ACTION:V1"),
                    anchor.deploymentId(),
                    address(anchor),
                    anchor.publish.selector,
                    anchorId,
                    commitment,
                    schemeVersion
                )
            );
            require(anchor.actionDigestOf(actionId) == expected, "digest of other arguments");
            model[anchorId] = Record(commitment, schemeVersion);
            firstDigest[actionId] = expected;
            used.push(actionId);
        } catch {
            require(!ok, "refused a call the model accepts");
            require(anchor.actionDigestOf(actionId) == firstDigest[actionId], "reverted call changed a digest");
        }
    }

    function publishWithoutRole(address caller, uint256 anchorSeed, bytes32 actionId) external {
        if (caller == publisher) return;
        outsiders.push(caller);
        bytes32 anchorId = anchorAt(bound(anchorSeed, 1, ANCHORS));
        vm.prank(caller);
        try anchor.publish(anchorId, bytes32(uint256(1)), 1, actionId) {
            revert("unauthorized publish");
        } catch {}
    }

    /// Nobody but governance can give a role, to itself or to another account.
    function grantWithoutAdmin(address caller, address account, bool adminRole) external {
        if (caller == anchor.defaultAdmin() || account == publisher) return;
        outsiders.push(account);
        bytes32 role = adminRole ? bytes32(0) : anchor.ANCHOR_PUBLISHER_ROLE();
        vm.prank(caller);
        try anchor.grantRole(role, account) {
            revert("unauthorized grant");
        } catch {}
    }
}

contract ResultAnchorInvariantTest is ResultAnchorFixture {
    AnchorHandler internal handler;

    function setUp() public override {
        super.setUp();
        handler = new AnchorHandler(anchor, PUBLISHER);
    }

    function targetContracts() public view returns (address[] memory targets) {
        targets = new address[](1);
        targets[0] = address(handler);
    }

    /// INV-09: a recorded anchor keeps its first commitment and scheme, and nothing else is recorded.
    function invariant_anchors_match_model() public view {
        for (uint256 i = 0; i <= 6; i++) {
            bytes32 anchorId = handler.anchorAt(i);
            (bytes32 commitment, uint16 schemeVersion) = handler.model(anchorId);
            _expectAnchor(anchorId, commitment, schemeVersion);
        }
    }

    /// INV-15, INV-16
    function invariant_stored_digest_never_changes() public view {
        for (uint256 i = 0; i < handler.usedCount(); i++) {
            bytes32 actionId = handler.used(i);
            assertEq(anchor.actionDigestOf(actionId), handler.firstDigest(actionId), "digest changed");
        }
    }

    /// INV-10: no account gains a role without governance.
    function invariant_roles_are_not_self_granted() public view {
        assertEq(anchor.defaultAdmin(), GOVERNANCE, "admin");
        assertTrue(anchor.hasRole(publisherRole, PUBLISHER), "publisher");
        assertTrue(!anchor.hasRole(publisherRole, GOVERNANCE), "governance holds no service role");
        for (uint256 i = 0; i < handler.outsiderCount(); i++) {
            address account = handler.outsiders(i);
            if (account == PUBLISHER) continue;
            assertTrue(!anchor.hasRole(publisherRole, account), "outsider got the publisher role");
            if (account != GOVERNANCE) {
                assertTrue(!anchor.hasRole(bytes32(0), account), "outsider got the admin role");
            }
        }
    }

    function invariant_deploymentId_and_balance_are_constant() public view {
        assertEq(anchor.deploymentId(), TEST_DEPLOYMENT_ID, "deploymentId");
        assertEq(address(anchor).balance, 0, "balance");
    }
}
