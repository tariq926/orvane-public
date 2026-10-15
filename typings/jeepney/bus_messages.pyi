# Type stub for jeepney.bus_messages (MIT). Checked against jeepney 0.9.0.

from jeepney import MatchRule, Message

class DBus:
    def AddMatch(self, rule: MatchRule | str) -> Message: ...
    def RemoveMatch(self, rule: MatchRule | str) -> Message: ...

message_bus: DBus
