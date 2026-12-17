"""Saved routines: replay with the same safety gate, never silently."""
import json, pathlib
class RoutineStore:
    def __init__(self, path):
        self.path=pathlib.Path(path)
        self.data=json.loads(self.path.read_text()) if self.path.exists() else {}
    def save(self, name, goal):
        self.data[name]=goal; self.path.write_text(json.dumps(self.data,indent=2))
    def get(self, name): return self.data[name]
    def names(self): return sorted(self.data)
