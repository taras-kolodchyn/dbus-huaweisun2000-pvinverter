import logging
import os
import struct

from pymodbus.datastore import ModbusServerContext, ModbusSlaveContext
from pymodbus.datastore import ModbusSequentialDataBlock
from pymodbus.server.sync import StartTcpServer

logging.basicConfig(level=logging.INFO)

PORT = int(os.getenv("MODBUS_SIM_PORT", "15020"))
UNIT_ID = int(os.getenv("MODBUS_SIM_UNIT", "1"))


def encode_u16(value):
    return value & 0xFFFF


def encode_s32(value):
    if value < 0:
        value = (1 << 32) + value
    return [(value >> 16) & 0xFFFF, value & 0xFFFF]


def encode_u32(value):
    return [(value >> 16) & 0xFFFF, value & 0xFFFF]


def encode_text(text, count):
    payload = text.encode("ascii").ljust(2 * count, b"\0")
    return list(struct.unpack(f">{count}H", payload))


block = ModbusSequentialDataBlock(0, [0] * 40000)

# Keep identity stable across discovery and subsequent TCP connections.
block.setValues(30000, encode_text("SUN2000-10KTL-M1", 15))
block.setValues(30015, encode_text("LAB-PV-0001", 10))
block.setValues(30035, encode_text("LAB-V1", 15))

block.setValues(32069, [encode_u16(2300)])
block.setValues(32070, [encode_u16(2310)])
block.setValues(32071, [encode_u16(2290)])
block.setValues(32072, encode_s32(12000))
block.setValues(32074, encode_s32(11800))
block.setValues(32076, encode_s32(11500))
block.setValues(32080, encode_s32(5800))
block.setValues(32084, [encode_u16(950)])
block.setValues(32085, [encode_u16(5000)])
block.setValues(32089, [encode_u16(0x0200)])  # On-grid
block.setValues(32106, encode_u32(123450))
block.setValues(30075, encode_u32(10000))
block.setValues(32064, encode_s32(6200))

# Three-phase Smart Meter. Import at the meter can coexist with PV generation.
block.setValues(37100, [1])
block.setValues(37101, encode_s32(2301) + encode_s32(2300) + encode_s32(2299))
block.setValues(37107, encode_s32(-350) + encode_s32(-220) + encode_s32(110))
block.setValues(37113, encode_s32(-1050) + encode_s32(30))
block.setValues(37117, [encode_u16(-999), 5001])
block.setValues(37119, encode_s32(12345) + encode_s32(67890) + encode_s32(123))
block.setValues(37125, [1])
block.setValues(37126, encode_s32(3980) + encode_s32(3990) + encode_s32(4000))
block.setValues(37132, encode_s32(-800) + encode_s32(-500) + encode_s32(250))
block.setValues(37138, [1])

store = ModbusSlaveContext(hr=block, zero_mode=True)
context = ModbusServerContext(slaves={UNIT_ID: store}, single=False)

logging.info("Starting Modbus simulator on 0.0.0.0:%s (unit %s)", PORT, UNIT_ID)
StartTcpServer(context, address=("0.0.0.0", PORT))
