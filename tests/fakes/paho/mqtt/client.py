"""Minimal stand-in for paho-mqtt 2.x: records what the bridge publishes and subscribes to."""

LAST = []  # every Client created


class Message:
    def __init__(self, topic, payload):
        self.topic, self.payload = topic, payload


class Client:
    def __init__(self, api_version, client_id=""):
        self.client_id = client_id
        self.published, self.subscribed, self.will = [], [], None
        self.on_connect = self.on_disconnect = self.on_message = None
        LAST.append(self)

    def username_pw_set(self, username, password=None):
        self.auth = (username, password)

    def tls_set(self):
        self.tls = True

    def will_set(self, topic, payload, retain=False):
        self.will = (topic, payload, retain)

    def reconnect_delay_set(self, lo, hi):
        pass

    def connect_async(self, host, port, keepalive):
        self.target = (host, port)

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def subscribe(self, topic):
        self.subscribed.append(topic)

    def publish(self, topic, payload, retain=False):
        self.published.append((topic, payload, retain))

    # test helpers
    def fake_connect(self, rc=0):
        self.on_connect(self, None, {}, rc, None)

    def fake_message(self, topic, payload):
        self.on_message(self, None, Message(topic, payload.encode()))
