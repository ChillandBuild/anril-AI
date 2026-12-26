import asyncio
from unittest.mock import Mock

from app.companion import memory_lab, store


def test_person_erasure_runs_before_conversations_are_deleted(monkeypatch):
    calls = []
    class Query:
        def __init__(self, table): self.table = table
        def select(self, *a): return self
        def eq(self, *a): return self
        def in_(self, *a): return self
        def order(self, *a): return self
        def range(self, *a): return self
        def delete(self):
            calls.append(('delete', self.table))
            return self
        def update(self, *a): return self
        def execute(self):
            return type('Result', (), {'data': [{'id': 'conversation'}] if self.table == 'companion_conversations' and not calls else []})()
    monkeypatch.setattr(store, 'get_supabase', lambda: type('DB', (), {'table': lambda self, name: Query(name)})())
    async def noop(*args): pass
    from app.companion.memory_v3 import pilot
    monkeypatch.setattr(pilot, 'forget_user', noop)
    monkeypatch.setattr(memory_lab, 'erasure_enabled', lambda: True, raising=False)
    monkeypatch.setattr(memory_lab, 'erase', lambda tenant, **kw: calls.append(('erase', tenant, kw)), raising=False)
    asyncio.run(store.forget_end_user('tenant', 'person'))
    assert calls[0] == ('erase', 'tenant', {'conversations': ['conversation']})
