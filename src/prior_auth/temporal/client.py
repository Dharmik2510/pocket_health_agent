"""One way to connect to Temporal, shared by workers and the CLI (same codec, same metrics)."""

import dataclasses

from temporalio.api.enums.v1 import IndexedValueType
from temporalio.api.operatorservice.v1 import AddSearchAttributesRequest, ListSearchAttributesRequest
from temporalio.client import Client
from temporalio.converter import default as default_converter
from temporalio.runtime import PrometheusConfig, Runtime, TelemetryConfig

from prior_auth.config import Settings
from prior_auth.temporal import search
from prior_auth.temporal.codec import EncryptionCodec

_TYPES = {"Keyword": IndexedValueType.INDEXED_VALUE_TYPE_KEYWORD, "Bool": IndexedValueType.INDEXED_VALUE_TYPE_BOOL}


async def connect(settings: Settings, with_metrics: bool = False) -> Client:
    converter = default_converter()
    if settings.payload_encryption_key:
        converter = dataclasses.replace(converter, payload_codec=EncryptionCodec(settings.payload_encryption_key))
    runtime = None
    if with_metrics and settings.prometheus_bind:
        runtime = Runtime(telemetry=TelemetryConfig(metrics=PrometheusConfig(bind_address=settings.prometheus_bind)))
    return await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        data_converter=converter,
        **({"runtime": runtime} if runtime else {}),
    )


async def search_attributes_ready(client: Client, namespace: str) -> bool:
    """True if our custom search attributes are registered (workflows only write them if so)."""
    try:
        resp = await client.operator_service.list_search_attributes(ListSearchAttributesRequest(namespace=namespace))
    except Exception:  # noqa: BLE001 - e.g. Temporal Cloud API key without operator rights
        return False
    return all(name in resp.custom_attributes for name in search.ALL)


async def register_search_attributes(client: Client, namespace: str) -> list[str]:
    resp = await client.operator_service.list_search_attributes(ListSearchAttributesRequest(namespace=namespace))
    missing = {k: _TYPES[v] for k, v in search.ALL.items() if k not in resp.custom_attributes}
    if missing:
        await client.operator_service.add_search_attributes(
            AddSearchAttributesRequest(namespace=namespace, search_attributes=missing))
    return sorted(missing)
