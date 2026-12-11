// SPDX-License-Identifier: UNLICENSED
// Test input of `build_abi.mjs compare` only. Not a contract of this project and never deployed.
pragma solidity 0.8.34;

contract Sample {
    event ValueSet(bytes32 indexed id, uint256 value);

    error ZeroValue();

    bytes32 public immutable deploymentId;
    uint64 private immutable limit;
    address private immutable owner;
    mapping(bytes32 => uint256) private values;

    constructor(bytes32 deploymentId_, uint64 limit_, address owner_) {
        deploymentId = deploymentId_;
        limit = limit_;
        owner = owner_;
    }

    function setValue(bytes32 id, uint256 value) external {
        if (value == 0) revert ZeroValue();
        values[id] = value;
        emit ValueSet(id, value);
    }

    function valueOf(bytes32 id) external view returns (uint256) {
        return values[id];
    }
}
