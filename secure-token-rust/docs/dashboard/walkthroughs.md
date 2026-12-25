# Walkthroughs

## Add a teammate

1. **Network.** Invite their device from the Tailscale admin console. This gives no access to Secure-Token.
2. **Application.** Open Teams and people, Invitations, Invite someone. Choose team, project, role and a starting wallet. With 0 tokens, their model requests are refused.
3. Copy the link and send it privately. No email is sent. It works once, for 7 days, for whoever opens it first.
4. They open the link on their device, confirm their name and save the key. The key is shown once.
5. They continue to IDE setup and copy the base URL, model ID and headers into Cline, with the provider set to OpenAI Compatible. They set the context window shown there.
6. They run Connection check. It tests the gateway, key, model, headers, limits, memory, an ordinary answer, a stream and a tool call separately. The last three spend a few tokens.
7. In Cline they ask for a small file edit. Only this step proves that the IDE can edit on that device.

## Publish work that others can reuse

This needs three people's parts: a requester, a reviewer who is someone else, and a teammate.

1. **Requester.** Agent workspace, Write a contract, with one checkable criterion on each line. Then Start a task and Run.
2. **Reviewer.** Open the task from Overview, give a verdict on each criterion and say what was checked.
3. **Requester.** Accept within the hour, and write a summary under Publish this summary to project memory.
4. **Teammate.** Search for it under Memory. The record shows its author, commit, source and why it can be read. Later tasks list the records they were given.

Work inside the IDE is not captured by itself. When a change is merged, an administrator moves the project to the new commit and someone indexes the content again.

## Claims

**An ordinary chat is not eligible.** Open it under Usage and wallet, Requests. The Coverage section shows that it has no approved contract. Coverage cannot be added afterwards.

**A covered request.**

1. Approve a contract. In the project page, open it and add its two headers in the IDE. An agent task sends them for you.
2. Make the request. Its Coverage section shows each condition.
3. Attach a snapshot from before the change and one from after, using the same environment and workload.
4. File the claim within 24 hours.
5. A reviewer opens it, sets the cause and ratings, and sees the calculation before submitting. Measured tests replace the reviewer's own test rating.
6. If it is payable and the reserve can cover it, one ledger entry moves simulated credits to the wallet. If the reserve is too low, nothing is credited until it is funded and reviewed again.
7. A rejected claim can be appealed once, within 7 days.
