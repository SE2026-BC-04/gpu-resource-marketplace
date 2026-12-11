// SPDX-License-Identifier: UNLICENSED
// PROPOSED, not frozen. DECLARATIONS ONLY, hand-written from CONTRACTS.md sections 6 and 10.
// No function body, not the contract, never deployed. Used only to let solc emit the ABI.
pragma solidity 0.8.34;

import {AccessControlDefaultAdminRules} from
    "@openzeppelin/contracts/access/extensions/AccessControlDefaultAdminRules.sol";

abstract contract ResultAnchor is AccessControlDefaultAdminRules {
    bytes32 public constant ANCHOR_PUBLISHER_ROLE = keccak256("ANCHOR_PUBLISHER_ROLE");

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
    {}

    function publish(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 actionId) external virtual;

    /// Unknown anchorId: returns (bytes32(0), 0). Does not revert.
    function getAnchor(bytes32 anchorId) external view virtual returns (bytes32 commitment, uint16 schemeVersion);

    function supportedSchemeVersion() external view virtual returns (uint16);

    function actionDigestOf(bytes32 actionId) external view virtual returns (bytes32);

    function deploymentId() external view virtual returns (bytes32);
}
