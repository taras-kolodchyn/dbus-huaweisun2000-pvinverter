from __future__ import annotations

from enum import Enum
from typing import Any

RawValue = int | str | bytes
Value = RawValue | float


def apply_gain(raw: RawValue, gain: float | None) -> Value:
    """Apply the same register scaling to individual and grouped reads."""
    if gain is None:
        return raw
    if not isinstance(raw, int):
        raise ValueError("Expected numeric register with gain")
    return raw / gain


class DataType(Enum):
    STRING = "string"
    UINT16_BE = "uint16"
    UINT32_BE = "uint32"
    INT16_BE = "int16"
    INT32_BE = "int32"
    BITFIELD16 = "bitfield16"
    BITFIELD32 = "bitfield32"
    MULTIDATA = "multidata"


def decode_string(value: bytes) -> str:
    return value.decode("utf-8", "replace").strip("\0")


def encode_uint_be(value: int, length: int) -> bytes:
    return int.to_bytes(value, length=length, byteorder="big", signed=False)


def decode_uint_be(value: bytes) -> int:
    return int.from_bytes(value, byteorder="big", signed=False)


def encode_int_be(value: int, length: int) -> bytes:
    return int.to_bytes(value, length=length, byteorder="big", signed=True)


def decode_int_be(value: bytes) -> int:
    return int.from_bytes(value, byteorder="big", signed=True)


def decode_bitfield(value: bytes) -> str:
    return "".join(format(byte, "08b") for byte in value)


def encode(value: Any, data_type: DataType) -> bytes:
    if data_type == DataType.UINT16_BE:
        return encode_uint_be(value, 2)
    elif data_type == DataType.UINT32_BE:
        return encode_uint_be(value, 4)
    elif data_type == DataType.INT16_BE:
        return encode_int_be(value, 2)
    elif data_type == DataType.INT32_BE:
        return encode_int_be(value, 4)
    elif data_type == DataType.MULTIDATA:
        if len(value) % 2 != 0:
            raise ValueError("Multidata value length must be a multiple of 2")
        payload: bytes = value
        return payload
    else:
        raise ValueError("Writing is not supported for register type")


def decode(value: bytes, data_type: DataType) -> RawValue:
    if data_type == DataType.STRING:
        return decode_string(value)
    elif data_type == DataType.UINT16_BE or data_type == DataType.UINT32_BE:
        return decode_uint_be(value)
    elif data_type == DataType.INT16_BE or data_type == DataType.INT32_BE:
        return decode_int_be(value)
    elif data_type == DataType.BITFIELD16 or data_type == DataType.BITFIELD32:
        return decode_bitfield(value)
    elif data_type == DataType.MULTIDATA:
        return value
    else:
        raise ValueError("Unknown register type")
