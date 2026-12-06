# Setting up Discord (beta)

On Discord, Shephrd is **a bot application** in a server. Setup creates a **private category** that only you and the bot can see, and each agent gets a channel in it. Shephrd connects out to Discord's Gateway, so nothing on your machine has to be reachable from the internet.

> [!NOTE]
> Discord support is new. It passes the test suite against a fake Discord API, but has seen little real use. [Open an issue](https://github.com/Zezenta/Shephrd/issues) if something does not work.

Discord messages are **not end-to-end encrypted**: Discord's servers can read your prompts and the agents' replies.

## What you need

- Linux with systemd, Python 3.10+, git and [Herdr](https://herdr.dev). No Node.js.
- A Discord account and a server where you can add bots. A server of your own, just for this, is best.

## Steps

1. **Create the application.** At the [Developer Portal](https://discord.com/developers/applications):
   1. *New Application*, give it a name.
   2. Open *Bot*. Turn on **Message Content Intent**: without it the bot receives your messages empty.
   3. *Reset Token* and copy the token.
2. Run the installer:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Zezenta/Shephrd/master/install.sh | bash
   ```

   Or, in an existing install, `./onboard.py --platform discord`.
3. Choose `discord` and paste the token (hidden as you type).
4. **Add the bot to your server.** Setup prints an invite link with the permissions the bot needs (view and manage channels, send messages, read history, manage roles in its own channels). Open it, pick the server, and press Enter in the terminal.
5. If the bot is in several servers, choose one by number.
6. **Who you are.** If you own the server, confirm it. Otherwise give your user ID: in Discord, *Settings → Advanced → Developer Mode*, then right-click your name → *Copy User ID*.
7. Setup creates the private category, named like the WhatsApp community (`Shephrd <hostname>` by default).
8. Optional voice provider and the `/sh` question, then it installs the dependencies and starts `shephrd`.

Open an agent in Herdr inside a project folder, and its channel appears in the category within seconds.

## Good to know

- Every agent channel copies the category's permissions. Do not give other people access to the category: they could read your code and the agents' output, even though they cannot give orders.
- If the log says **code 4014**, Message Content Intent is off. Turn it on in the Developer Portal and restart Shephrd.
- Only your account gives orders. To allow someone else, add `dc:<their user id>` to `SHEPHRD_ALLOWED_SENDERS`.

## Where things are

| | |
|---|---|
| Settings | `~/.config/herdr/shephrd.env` (`SHEPHRD_DISCORD_*`) |
| Files received | `~/.cache/shephrd/media` |
| Service | `shephrd.service` (user unit) |
