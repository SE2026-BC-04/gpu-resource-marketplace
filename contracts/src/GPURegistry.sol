// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {
    AccessControlDefaultAdminRules
} from "@openzeppelin/contracts/access/extensions/AccessControlDefaultAdminRules.sol";

import {ACTION_DOMAIN} from "./ActionDigest.sol";

/// Provider wallet registry (C-ABI CONTRACTS.md sections 4 and 10). A `ref` is registered once; its version starts
/// at 1 and only increases. An inactive record comes back only through `reactivateProvider`.
contract GPURegistry is AccessControlDefaultAdminRules {
    bytes32 public constant REGISTRAR_ROLE = keccak256("REGISTRAR_ROLE");

    bytes32 public immutable deploymentId;

    struct Provider {
        address wallet;
        uint64 version; // 0 means unknown
        bool active;
    }

    mapping(bytes32 ref => Provider) private _providers;
    /// An entry is written once and never changed.
    mapping(bytes32 actionId => bytes32 digest) private _actionDigests;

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
    {
        if (deploymentId_ == bytes32(0)) revert ZeroValue();
        deploymentId = deploymentId_;
    }

    /// Order of checks in every write: role, non-zero action ID, unused action ID, then the function's conditions.
    modifier unusedAction(bytes32 actionId) {
        if (actionId == bytes32(0)) revert ZeroValue();
        if (_actionDigests[actionId] != bytes32(0)) revert ActionIdUsed();
        _;
    }

    function registerProvider(bytes32 ref, address wallet, bytes32 actionId)
        external
        onlyRole(REGISTRAR_ROLE)
        unusedAction(actionId)
    {
        if (ref == bytes32(0) || wallet == address(0)) revert ZeroValue();
        if (_providers[ref].version != 0) revert ProviderExists();

        bytes32 digest = keccak256(
            abi.encode(ACTION_DOMAIN, deploymentId, address(this), this.registerProvider.selector, ref, wallet)
        );
        _actionDigests[actionId] = digest;
        _providers[ref] = Provider(wallet, 1, true);
        emit ProviderRegistered(ref, wallet, 1, actionId, digest);
    }

    function updateProvider(bytes32 ref, address wallet, uint64 expectedVersion, bytes32 actionId)
        external
        onlyRole(REGISTRAR_ROLE)
        unusedAction(actionId)
    {
        Provider storage provider = _existing(ref);
        if (!provider.active) revert ProviderInactive();
        if (provider.version != expectedVersion) revert StaleProviderVersion();
        if (wallet == address(0)) revert ZeroValue();

        bytes32 digest = keccak256(
            abi.encode(
                ACTION_DOMAIN, deploymentId, address(this), this.updateProvider.selector, ref, wallet, expectedVersion
            )
        );
        _actionDigests[actionId] = digest;
        uint64 version = expectedVersion + 1;
        provider.wallet = wallet;
        provider.version = version;
        emit ProviderUpdated(ref, wallet, version, actionId, digest);
    }

    function deactivateProvider(bytes32 ref, uint64 expectedVersion, bytes32 actionId)
        external
        onlyRole(REGISTRAR_ROLE)
        unusedAction(actionId)
    {
        Provider storage provider = _existing(ref);
        if (!provider.active) revert ProviderInactive();
        if (provider.version != expectedVersion) revert StaleProviderVersion();

        bytes32 digest = keccak256(
            abi.encode(
                ACTION_DOMAIN, deploymentId, address(this), this.deactivateProvider.selector, ref, expectedVersion
            )
        );
        _actionDigests[actionId] = digest;
        uint64 version = expectedVersion + 1;
        provider.version = version;
        provider.active = false;
        emit ProviderDeactivated(ref, version, actionId, digest);
    }

    function reactivateProvider(bytes32 ref, address wallet, uint64 expectedVersion, bytes32 actionId)
        external
        onlyRole(REGISTRAR_ROLE)
        unusedAction(actionId)
    {
        Provider storage provider = _existing(ref);
        if (provider.active) revert ProviderAlreadyActive();
        if (provider.version != expectedVersion) revert StaleProviderVersion();
        if (wallet == address(0)) revert ZeroValue();

        bytes32 digest = keccak256(
            abi.encode(
                ACTION_DOMAIN,
                deploymentId,
                address(this),
                this.reactivateProvider.selector,
                ref,
                wallet,
                expectedVersion
            )
        );
        _actionDigests[actionId] = digest;
        uint64 version = expectedVersion + 1;
        _providers[ref] = Provider(wallet, version, true);
        emit ProviderReactivated(ref, wallet, version, actionId, digest);
    }

    /// An unknown `ref` returns (address(0), 0, false). Does not revert.
    function getProvider(bytes32 ref) external view returns (address wallet, uint64 version, bool active) {
        Provider storage provider = _providers[ref];
        return (provider.wallet, provider.version, provider.active);
    }

    function actionDigestOf(bytes32 actionId) external view returns (bytes32) {
        return _actionDigests[actionId];
    }

    function _existing(bytes32 ref) private view returns (Provider storage provider) {
        provider = _providers[ref];
        if (provider.version == 0) revert ProviderUnknown();
    }
}
