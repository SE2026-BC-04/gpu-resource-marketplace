// SPDX-License-Identifier: UNLICENSED
// Test input of `build_abi.mjs compare` only. Not a contract of this project and never deployed.
pragma solidity 0.8.34;

abstract contract Sample {
    event ValueSet(bytes32 indexed id, uint256 value);

    error ZeroValue();

    constructor(bytes32 deploymentId_, uint64 limit_, address owner_) {}

    function setValue(bytes32 id, uint256 value) external virtual;

    function valueOf(bytes32 id) external view virtual returns (uint256);

    function deploymentId() external view virtual returns (bytes32);
}
