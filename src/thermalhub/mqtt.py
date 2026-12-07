# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""Home Assistant over MQTT: discovery, state every history sample, and a preset select.

Topics, with <node> = thermalhub_<host>:
  thermalhub/<node>/status        online / offline (retained, offline is the last will)
  thermalhub/<node>/state         JSON of every temperature, rpm and duty, plus alerts and preset
  thermalhub/<node>/preset/set    a preset name applies that preset
  <prefix>/<component>/<node>/<object>/config   discovery (retained), prefix "homeassistant"
"""

import json
import logging
import socket

from .util import slug

log = logging.getLogger("thermalhub.mqtt")


class MqttBridge:
    def __init__(self, ctl, cfg):
        self.ctl, self.cfg = ctl, cfg
        self.node = "thermalhub_" + slug(socket.gethostname()).replace("-", "_")
        self.base = f"thermalhub/{self.node}"
        self.client = None
        self.connected = False
        self.error = None
        self.announced = None  # (component, object) pairs of the last discovery, to delete removed ones
        self.signature = None  # the last discovery's content, to re-announce when anything changes

    # ------------------------------------------------------------------ connection
    def start(self):
        try:
            import paho.mqtt.client as mqtt
            from paho.mqtt.enums import CallbackAPIVersion
        except ImportError:
            self.error = "paho-mqtt not installed"
            return
        c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=self.node)
        if self.cfg.get("username"):
            c.username_pw_set(self.cfg["username"], self.cfg.get("password") or None)
        if self.cfg.get("tls"):
            c.tls_set()
        c.will_set(f"{self.base}/status", "offline", retain=True)
        c.reconnect_delay_set(1, 60)
        c.on_connect, c.on_disconnect, c.on_message = self._on_connect, self._on_disconnect, self._on_message
        self.client = c
        c.connect_async(self.cfg["host"], int(self.cfg.get("port") or 1883), 60)
        c.loop_start()

    def stop(self):
        if self.client:
            self.client.publish(f"{self.base}/status", "offline", retain=True)
            self.client.disconnect()
            self.client.loop_stop()
            self.client = None
        self.connected = False

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code != 0:
            self.connected, self.error = False, f"broker refused the connection: {reason_code}"
            log.warning("MQTT: %s", self.error)
            return
        self.connected, self.error, self.signature = True, None, None
        log.info("MQTT connected to %s:%s", self.cfg["host"], self.cfg.get("port") or 1883)
        client.subscribe(f"{self.base}/preset/set")
        client.publish(f"{self.base}/status", "online", retain=True)
        self.announce()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected = False
        if reason_code != 0:
            self.error = f"disconnected: {reason_code}"

    def _on_message(self, client, userdata, msg):
        name = msg.payload.decode(errors="replace").strip()
        try:
            self.ctl.apply_preset({"name": name})
            log.info("MQTT: applied preset '%s'", name)
        except Exception as e:
            log.warning("MQTT: preset '%s': %s", name, e)
        self.publish_state()

    # ------------------------------------------------------------------ discovery and state
    def _entities(self):
        """[(component, object id, config)] for everything ThermalHub can report."""
        state = f"{self.base}/state"
        out = []
        for s in self.ctl.sources():
            key = f"temp:{s['id']}"
            out.append(
                (
                    "sensor",
                    slug(key),
                    {
                        "name": s["label"],
                        "device_class": "temperature",
                        "unit_of_measurement": "°C",
                        "state_class": "measurement",
                        "value_template": f"{{{{ value_json['{key}'] }}}}",
                    },
                )
            )
        for ch in self.ctl.channels().values():
            name = f"{ch.group} {ch.label}"
            for kind, unit, icon in (("rpm", "rpm", "mdi:fan"), ("duty", "%", "mdi:gauge")):
                key = f"{kind}:{ch.id}"
                out.append(
                    (
                        "sensor",
                        slug(key),
                        {
                            "name": f"{name} {'speed' if kind == 'rpm' else 'duty'}",
                            "unit_of_measurement": unit,
                            "icon": icon,
                            "state_class": "measurement",
                            "value_template": f"{{{{ value_json['{key}'] }}}}",
                        },
                    )
                )
        out.append(
            (
                "binary_sensor",
                "stall",
                {
                    "name": "Fan or pump stopped",
                    "device_class": "problem",
                    "value_template": "{{ 'ON' if value_json.alerts else 'OFF' }}",
                },
            )
        )
        out.append(
            (
                "select",
                "preset",
                {
                    "name": "Preset",
                    "icon": "mdi:tune",
                    "options": sorted(self.ctl.state["presets"]) or ["(none)"],
                    "command_topic": f"{self.base}/preset/set",
                    "value_template": "{{ value_json.preset if value_json.preset else '(none)' }}",
                },
            )
        )
        device = {
            "identifiers": [self.node],
            "name": f"ThermalHub {socket.gethostname()}",
            "manufacturer": "ThermalHub",
            "model": "Fan and RGB control",
        }
        for _, oid, conf in out:
            conf.update(
                unique_id=f"{self.node}_{oid}",
                object_id=f"{self.node}_{oid}",
                state_topic=state,
                availability_topic=f"{self.base}/status",
                device=device,
            )
        return out

    def announce(self, ents=None):
        """Publish discovery (retained). Removed entities get an empty config, which deletes them."""
        if not (self.client and self.connected):
            return
        prefix = self.cfg.get("discovery_prefix") or "homeassistant"
        ents = self._entities() if ents is None else ents
        self.signature = json.dumps(ents, sort_keys=True)
        now = {(comp, oid) for comp, oid, _ in ents}
        for comp, oid in (self.announced or set()) - now:
            self.client.publish(f"{prefix}/{comp}/{self.node}/{oid}/config", "", retain=True)
        for comp, oid, conf in ents:
            self.client.publish(f"{prefix}/{comp}/{self.node}/{oid}/config", json.dumps(conf), retain=True)
        self.announced = now

    def publish_state(self, values=None):
        if not (self.client and self.connected):
            return
        if values is None:
            values = self.ctl.current_values()
        ents = self._entities()
        if json.dumps(ents, sort_keys=True) != self.signature:
            self.announce(ents)  # a sensor, channel or preset was added, renamed or removed
        payload = {**values, "alerts": len(self.ctl.alerts), "preset": self.ctl.last_preset}
        self.client.publish(f"{self.base}/state", json.dumps(payload))

    def describe(self):
        return {"enabled": True, "connected": self.connected, "error": self.error, "node": self.node}
