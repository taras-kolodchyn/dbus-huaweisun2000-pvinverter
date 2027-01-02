"""Block selection, per-device cache and FC03 fallbacks on one session."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
import struct
import time

from .modbus_groups import (
    _MAIN_DATA_RANGE,
    _DEVICE_STATUS,
    _PV_INPUT_DATA_RANGE,
    _AUXILIARY_DATA_RANGES,
    _LEGACY_MAIN_DATA_RANGE,
    _LIVE_COMBINED_DATA_RANGE,
    _decode_range_register,
    Batch,
    ReadGroup,
    Register,
    GroupCache,
)
from .sun2000_modbus import inverter
from .health_alarms import Alerts


class BlockReader:
    """Own the read strategy for one inverter. Never retry a mismatched reply."""

    def __init__(
        self, device: inverter.Sun2000, clock: Callable[[], float], log: logging.Logger
    ) -> None:
        self._device = device
        self._clock = clock
        self._log = log
        self._main_range = _MAIN_DATA_RANGE
        self._rejected_combined_ends: set[int] = set()
        self._disabled_optional_keys: set[str] = set()
        self._cache = GroupCache(clock)
        self._pv_refresh_failed = False

    def discard_sample(self) -> None:
        self._cache = GroupCache(self._clock)

    def disabled(self, key: str) -> bool:
        return key in self._disabled_optional_keys

    def string_timestamp(self) -> float | None:
        now = self._clock()
        stamp = self._cache.stamp(_PV_INPUT_DATA_RANGE, now)
        if self._pv_refresh_failed or not 0 <= now - stamp <= 12:
            return None
        return stamp

    def collect(self) -> Batch:
        self._pv_refresh_failed = False
        batch_values = self._read_live_batch_values()
        for group in _AUXILIARY_DATA_RANGES:
            batch_values.update(self._read_range_group(group))
        return batch_values

    def _read_range_group(self, group: ReadGroup) -> Batch:
        optional_key = group.get("optional_key")
        cached_values = self._cache.lookup(group)
        read_kwargs = self._build_group_read_kwargs(group, cached_values)

        if optional_key in self._disabled_optional_keys:
            return dict(cached_values or {})

        if cached_values is not None and self._cache.fresh(group, cached_values):
            return dict(cached_values)

        try:
            payload = self._device.read_range(
                group["start"],
                end_address=group["end"],
                **read_kwargs,
            )
        except inverter.InvalidResponseError:
            # The connection is no longer in sync. A cached sample must not
            # conceal the failure from the service's offline handling.
            raise
        except inverter.UnsupportedRegisterError as err:
            if optional_key is not None:
                self.disable(optional_key, group, err)
                return dict(cached_values or {})
            raise
        except Exception as err:
            self._log.debug(
                "Batch read %s-%s unavailable, falling back to single reads: %s",
                group["start"],
                group["end"],
                err,
            )
            return self._after_failed_read(group, cached_values, err)

        values = self._decode_group_payload(
            group,
            payload,
            payload_start=group["start"],
        )
        self._cache.store(group, values)
        return values

    def _after_failed_read(
        self, group: ReadGroup, cached_values: Batch | None, err: Exception
    ) -> Batch:
        if cached_values is not None:
            if "/Ac/MaxPower" in group["registers"]:
                # A missed refresh cannot extend the one-hour rating lease.
                raise ConnectionError("Expired inverter rating") from err
            if group is _PV_INPUT_DATA_RANGE:
                self._pv_refresh_failed = True
            self._log.debug(
                "Using cached values for range %s-%s after read failure",
                group["start"],
                group["end"],
            )
            return dict(cached_values)
        return {}

    @staticmethod
    def _build_group_read_kwargs(
        group: ReadGroup, cached_values: Batch | None
    ) -> dict[str, int]:
        if group.get("refresh_interval_s") is not None and cached_values is not None:
            return {"retries": 1, "retry_delay": 0}
        return {}

    def _decode_group_payload(
        self, group: ReadGroup, payload: bytes, *, payload_start: int
    ) -> Batch:
        values = {}
        for key, register in group["registers"].items():
            try:
                values[key] = _decode_range_register(payload, payload_start, register)
            except (ValueError, TypeError, OverflowError, struct.error) as err:
                self._log.warning(
                    "Could not decode %s from batch %s-%s: %s",
                    key,
                    group["start"],
                    group["end"],
                    err,
                )
        return values

    def _read_live_batch_values(self) -> Batch:
        pv_cached_values = self._cache.lookup(_PV_INPUT_DATA_RANGE)
        if (
            self._main_range["end"] not in self._rejected_combined_ends
            and _PV_INPUT_DATA_RANGE["optional_key"] not in self._disabled_optional_keys
            and not self._cache.fresh(_PV_INPUT_DATA_RANGE, pv_cached_values)
        ):
            combined_kwargs = self._build_group_read_kwargs(
                _PV_INPUT_DATA_RANGE,
                pv_cached_values,
            )
            try:
                payload = self._device.read_range(
                    _LIVE_COMBINED_DATA_RANGE["start"],
                    end_address=self._main_range["end"],
                    **combined_kwargs,
                )
            except inverter.InvalidResponseError:
                raise
            except inverter.UnsupportedRegisterError:
                self._rejected_combined_ends.add(self._main_range["end"])
            except Exception as err:
                self._log.debug(
                    "Combined live read %s-%s unavailable, "
                    "falling back to separate reads: %s",
                    _LIVE_COMBINED_DATA_RANGE["start"],
                    self._main_range["end"],
                    err,
                )
            else:
                batch_values = self._decode_group_payload(
                    self._main_range,
                    payload,
                    payload_start=_LIVE_COMBINED_DATA_RANGE["start"],
                )
                pv_values = self._decode_group_payload(
                    _PV_INPUT_DATA_RANGE,
                    payload,
                    payload_start=_LIVE_COMBINED_DATA_RANGE["start"],
                )
                self._cache.store(_PV_INPUT_DATA_RANGE, pv_values)
                batch_values.update(pv_values)
                return batch_values

        try:
            batch_values = self._read_range_group(self._main_range)
        except inverter.UnsupportedRegisterError:
            if self._main_range is _LEGACY_MAIN_DATA_RANGE:
                raise
            # A gap before 32089 may reject the extended block even when the
            # device supports the status word. Keep the original power block.
            self._main_range = _LEGACY_MAIN_DATA_RANGE
            batch_values = self._read_range_group(self._main_range)
        batch_values.update(self._read_range_group(_PV_INPUT_DATA_RANGE))
        return batch_values

    def device_status(self, batch_values: Batch) -> int | None:
        key = "_device_status"
        if key in self._disabled_optional_keys:
            return None
        value = batch_values.get(key)
        if value is None:
            try:
                value = self._device.read(_DEVICE_STATUS, retries=1)
            except inverter.InvalidResponseError:
                raise
            except inverter.UnsupportedRegisterError as err:
                address = _DEVICE_STATUS.value.address
                self.disable(key, {"start": address, "end": address}, err)
                return None
            except Exception as err:
                self._log.debug("Device status unavailable: %s", err)
                return None
        # The common decoder divides by gain even for the U16 enum (gain 1).
        return int(value) if value is not None else None

    def disable(
        self, optional_key: str, group: Mapping[str, object], err: Exception
    ) -> None:
        if optional_key in self._disabled_optional_keys:
            return
        self._disabled_optional_keys.add(optional_key)
        self._log.info(
            "Disabling optional Modbus range %s-%s after hardware reject: %s",
            group["start"],
            group["end"],
            err,
        )

    def value(
        self, key: str, register: Register, batch_values: Batch
    ) -> inverter.Value:
        if key in batch_values:
            return batch_values[key]
        return self._device.read(register)


class AlarmReader:
    """Optional one-minute alarm poll, independent of power and energy caches."""

    def __init__(self, device: inverter.Sun2000, clock: Callable[[], float]) -> None:
        self._device = device
        self._clock = clock
        self._disabled: set[int] = set()
        self._alerts: Alerts | None = None
        self._alarm_due = 0.0

    def discard_sample(self) -> None:
        self._alerts = None
        self._alarm_due = 0.0

    def _alarm_words(self, address: int, count: int) -> tuple[int, ...] | None:
        if address in self._disabled:
            return None
        try:
            data = self._device.read_range(
                address, quantity=count, retries=1, retry_delay=0
            )
            return struct.unpack(f">{count}H", data)
        except inverter.InvalidResponseError:
            raise
        except inverter.UnsupportedRegisterError:
            self._disabled.add(address)
        except Exception as exc:
            logging.getLogger(__name__).debug(
                "Alarm read unavailable at %s: %s", address, exc
            )
        return None

    def poll(self) -> Alerts | None:
        now = self._clock()
        if now >= self._alarm_due:
            self._alerts = None
            started = time.time()
            flags = self._alarm_words(32008, 3)
            fault = self._alarm_words(32090, 1)
            self._alerts = Alerts(
                (flags[0], flags[1], flags[2]) if flags else None,
                fault[0] if fault and fault[0] != 65535 else None,
                started,
            )
            self._alarm_due = now + 60
        return self._alerts
