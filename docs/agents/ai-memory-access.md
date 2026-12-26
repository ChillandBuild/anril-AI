# AI & Memory access

Open **Operator Console → Client → AI & Memory Policy**. Confirm the business name before saving. These settings apply to one business. Refresh an open customer page after saving. The server checks access again on each settings request.

| Control | What changes when saved |
| --- | --- |
| Customer settings | Shows AI & Memory Settings and permits the corresponding settings, history and Playground setup requests. An agent still on Card keeps its existing editor and can inspect its current setup. |
| AI and memory runtime | Lets the client's already configured agents use the provisioned service. A client with no configured agents stays on the existing chat path. |
| Start new agents on Mem0 | Requires explicit choices of memory engine, reply model and writer for new agents. Enable customer settings and runtime access first. Existing agents keep their assignments. |

Set allowed models, credentials, budgets and optional permissions in this same policy. Only an Anril administrator adds keys. A model must also have usable credentials and pricing before use. Customer settings, live access and creation are distinct decisions. Saving any of these switches does not import conversations, migrate an agent, select a model or enable deletion.

## Operating safely

- Test with an isolated client first. Check that another client's access stays off and that a Card agent still replies through its existing path.
- To stop new enrolments, turn off **Start new agents on Mem0**. Turning off customer settings hides the controls. Agents already using the service continue to need it. The server refuses a runtime shutoff while configured agent rows exist.
- The server stores access in the existing versioned client policy. Reload after a conflicting save. Older policies without a runtime decision keep their previous pilot access until an operator changes it. New clients start without access.
- During an upgrade, keep existing pilot membership in place for any clients still inheriting it. Remove web build flags only after all frontend and backend instances run this release. Old servers do not understand the new policy fields. Before rolling back binaries, check for clients relying on new settings or migrations.

## One-time server setup

The operator page needs the existing Release B Postgres schema, runtime role and connection. A production server without that storage shows an unavailable state. Never substitute temporary local files. No new schema is required for the policy fields.

Provision the worker service separately with ANRIL_RELEASE_B_RUNTIME_ENABLED=1, the encryption secret, pricing and the existing worker infrastructure. Starting workers can resume pending work. Storage credentials alone cannot start them. The service switch is for deployment and emergencies only. Once provisioned, individual client changes require no rebuild or restart.

The old web and API screen flags no longer grant access. The old global new-agent defaults flag has no effect. Leave the legacy native Mem0 host and permanent chat deletion switches alone. Neither is needed to use the console.
