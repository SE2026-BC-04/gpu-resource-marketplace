// SPDX-License-Identifier: UNLICENSED
// PROPOSED, not frozen. DECLARATIONS ONLY, hand-written from CONTRACTS.md sections 4 and 10.
// No function body, not the contract, never deployed. Used only to let solc emit the ABI.
pragma solidity 0.8.34;

import {AccessControlDefaultAdminRules} from
    "@openzeppelin/contracts/access/extensions/AccessControlDefaultAdminRules.sol";

abstract contract GPURegistry is AccessControlDefaultAdminRules {
    bytes32 public constant REGISTRAR_ROLE = keccak256("REGISTRAR_ROLE");

    event ProviderRegistered(
        bytes32 indexed ref, address indexed wallet, uint64 version, bytes32 indexed actionId, bytes32 actionDigest
    );
    event ProviderUpdated(
        bytes32 indexed ref, address indexed wallet, uint64 version, bytes32 indexed actionId, bytes32 actionDigest
    );
    event ProviderReactivated(
        bytes32 indexed ref, address indexed wallet, uint64 version, bytes32 indexed actionId, bytes32 actionDigest
    );
    event ProviderDeactivated(bytes32 indexed ref, uint64 version, bytes32 indexed actionId, bytes32 actionDigest);

    error ZeroValue();
    error ProviderExists();
    error ProviderUnknown();
    error ProviderInactive();
    error ProviderAlreadyActive();
    error StaleProviderVersion();
    error ActionIdUsed();

    constructor(bytes32 deploymentId_, uint48 initialAdminDelay, address initialGovernance)
        AccessControlDefaultAdminRules(initialAdminDelay, initialGovernance)
    {}

    function registerProvider(bytes32 ref, address wallet, bytes32 actionId) external virtual;

    function updateProvider(bytes32 ref, address wallet, uint64 expectedVersion, bytes32 actionId) external virtual;

    function deactivateProvider(bytes32 ref, uint64 expectedVersion, bytes32 actionId) external virtual;

    function reactivateProvider(bytes32 ref, address wallet, uint64 expectedVersion, bytes32 actionId)
        external
        virtual;

    /// Unknown ref: returns (address(0), 0, false). Does not revert.
    function getProvider(bytes32 ref) external view virtual returns (address wallet, uint64 version, bool active);

    function actionDigestOf(bytes32 actionId) external view virtual returns (bytes32);

    function deploymentId() external view virtual returns (bytes32);
}
