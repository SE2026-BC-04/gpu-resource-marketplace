// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {
    AccessControlDefaultAdminRules
} from "@openzeppelin/contracts/access/extensions/AccessControlDefaultAdminRules.sol";

import {ACTION_DOMAIN} from "./ActionDigest.sol";

/// Write-once record of result commitments (C-ABI CONTRACTS.md sections 6 and 10). The contract does not verify the
/// commitment or anything behind it: it trusts the publisher.
contract ResultAnchor is AccessControlDefaultAdminRules {
    bytes32 public constant ANCHOR_PUBLISHER_ROLE = keccak256("ANCHOR_PUBLISHER_ROLE");

    /// The only commitment scheme accepted (C-ABI SIGNING.md section 3).
    uint16 public constant supportedSchemeVersion = 1;

    bytes32 public immutable deploymentId;

    struct Anchor {
        bytes32 commitment; // 0 means no record
        uint16 schemeVersion;
    }

    /// An entry is written once and never changed.
    mapping(bytes32 anchorId => Anchor) private _anchors;
    /// An entry is written once and never changed.
    mapping(bytes32 actionId => bytes32 digest) private _actionDigests;

    event ResultAnchored(
        bytes32 indexed anchorId,
        bytes32 commitment,
        uint16 schemeVersion,
        bytes32 indexed actionId,
        bytes32 actionDigest
    );

    error ZeroValue();
    error UnsupportedScheme();
    error AnchorConflict();
    error ActionIdUsed();

    constructor(bytes32 deploymentId_, uint48 initialAdminDelay, address initialGovernance)
        AccessControlDefaultAdminRules(initialAdminDelay, initialGovernance)
    {
        if (deploymentId_ == bytes32(0)) revert ZeroValue();
        deploymentId = deploymentId_;
    }

    /// Order of checks: role, non-zero action ID, unused action ID, then the values and the record.
    function publish(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 actionId)
        external
        onlyRole(ANCHOR_PUBLISHER_ROLE)
    {
        if (actionId == bytes32(0)) revert ZeroValue();
        if (_actionDigests[actionId] != bytes32(0)) revert ActionIdUsed();
        if (anchorId == bytes32(0) || commitment == bytes32(0)) revert ZeroValue();
        if (schemeVersion != supportedSchemeVersion) revert UnsupportedScheme();
        if (_anchors[anchorId].commitment != bytes32(0)) revert AnchorConflict();

        bytes32 digest = keccak256(
            abi.encode(
                ACTION_DOMAIN, deploymentId, address(this), this.publish.selector, anchorId, commitment, schemeVersion
            )
        );
        _actionDigests[actionId] = digest;
        _anchors[anchorId] = Anchor(commitment, schemeVersion);
        emit ResultAnchored(anchorId, commitment, schemeVersion, actionId, digest);
    }

    /// An unknown `anchorId` returns (0, 0). Does not revert.
    function getAnchor(bytes32 anchorId) external view returns (bytes32 commitment, uint16 schemeVersion) {
        Anchor storage anchor = _anchors[anchorId];
        return (anchor.commitment, anchor.schemeVersion);
    }

    function actionDigestOf(bytes32 actionId) external view returns (bytes32) {
        return _actionDigests[actionId];
    }
}
