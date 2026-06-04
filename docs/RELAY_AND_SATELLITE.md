# Relay & satellite (opt-in connectivity)

By default Koan is fully local. The **Connected** tier adds optional
cross-device features:

- A **relay** — a hosted service that routes messages between your devices.
- A **satellite** — a companion phone app that pairs with your Koan.

This is **off until you turn it on**, and when on, traffic between your devices
is **end-to-end encrypted**. The relay routes but cannot read message content.

> This repository ships the relay **client** and the integration code. The
> hosted **relay server** is a separate, private service and is not part of this
> repository.

## What you can do with it

- Chat with Koan from your phone.
- Send a command to a paired device (for example, "take a screenshot") and get
  the result back.
- Let Koan span more than one machine.

## Access is gated

During public beta, connecting to the hosted relay is **access-controlled on the
server side** (beta approval). This is a deliberate safety and abuse-prevention
measure, not a code restriction in this repository. You can:

- Use the local-first Core tier with no account at all, or
- Request beta access to use the hosted relay, or
- Point the client at your own relay deployment if you run one.

## The encryption boundary (recap)

```
 phone  ──[E2E encrypted]──►  relay  ──[E2E encrypted]──►  desktop Koan
                              │
                   sees: device id + timestamp
                   cannot see: message content
```

- **End-to-end encrypted:** content is encrypted between your devices.
- **Relay sees metadata only:** which device, and when — never the content.

See [DATA.md](DATA.md) for the full data map.

## Pairing flow (high level)

1. Enable the Connected tier in your local Koan.
2. Authenticate to the relay (beta-gated).
3. Pair the satellite (phone) with your Koan; keys are exchanged so traffic is
   end-to-end encrypted.
4. Messages and commands now route between your devices through the relay.

## Companion app

The companion phone app is distributed separately and updates over the air. It
verifies update integrity before installing. (App distribution and the relay
server are operated as separate services and are outside this repository.)

## Revoking access

If a device is lost or you want to disconnect it:

- Revoke the device's access/token on the relay.
- Clear the device's local store.

After revocation, that device can no longer route through the relay.

## Safety notes

- Treat any command capability (e.g. remote screenshots) as sensitive; only pair
  devices you control.
- Gated-tier capabilities (computer control, etc.) remain independently disabled
  by default even when the relay is connected. See
  [THREAT_MODEL.md](THREAT_MODEL.md).
