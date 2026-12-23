"""Restore old local message records; new input is kept verbatim."""
import json
from secret_store import reveal

def restore(event):
    event=dict(event);text=event.get('content','')
    for ref,value in event.get('sensitive_values',{}).items():
        text=text.replace('['+ref+']',reveal(value))
    event['content']=text;event.pop('sensitive_values',None)
    return event

def migrate(store):
    # Idempotent transaction: failure keeps the original encrypted records.
    with store.lock,store.db:
        rows=store.db.execute("SELECT key,payload FROM inbox WHERE json_type(payload,'$.sensitive_values')='object'").fetchall()
        for row in rows:
            event=restore(json.loads(row['payload']))
            store.db.execute('UPDATE inbox SET payload=? WHERE key=?',(json.dumps(event,ensure_ascii=False),row['key']))
