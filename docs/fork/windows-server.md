# Use Windows Server from anywhere

Keep your projects and coding providers on one Windows Server x64 machine. The other devices only need T3 Connect. Anyone with access to your account can work on the server, including in its terminal.

1. Use your own Windows account with a password and permission to run PowerShell as administrator. Install [Git for Windows](https://git-scm.com/download/win) and sign in to a coding provider on the server. Check for an existing T3 service or hand-made task first. If it serves another home, stop here. Windows uses one T3 service per account.
2. Get the **-win32-x64.zip** and **SHA256SUMS** from the [same release](https://github.com/scuttletoby/t3code/releases/latest). Check the ZIP with `Get-FileHash` against its entry. Only run an unsigned build if you trust its source. Extract the whole ZIP to a private folder.
3. Choose a fresh data folder for this fork. Never reuse or copy a stock T3 home. It would share the same Connect identity. In the extracted folder, open PowerShell **as administrator with the same account** and run

   ```powershell
   .\t3.exe up --always-on --base-dir "$env:LOCALAPPDATA\T3 Fork"
   ```

   On retries and upgrades, use the same dedicated fork folder in every command. Allow a restart only when work can stop. Open the private sign-in link on any trusted device and approve **Publish this environment**. Enter your Windows password at the Windows prompt. Task Scheduler stores it and runs T3 with normal permissions. No incoming port is needed.

4. Wait for T3 to confirm reachability and a signed-in provider. On the Windows laptop and MacBook open [app.t3.codes](https://app.t3.codes). On iPhone install [T3 Code](https://apps.apple.com/app/id6787819824). Sign in with the same T3 account everywhere and choose the server. With Wi-Fi off on the phone, send a message and check it appears in both browsers.

Run the same command again to resume or repair. Check `.\t3.exe service status --base-dir "$env:LOCALAPPDATA\T3 Fork"` and `.\t3.exe connect status --base-dir "$env:LOCALAPPDATA\T3 Fork"` if needed. If policy blocks startup, ask your administrator for **Log on as a batch job**. For a blocked tunnel, check DNS, outbound HTTPS and Cloudflare port 7844.

The existing service keeps automatic updates. To return to sign-in only, run `.\t3.exe service uninstall --base-dir "$env:LOCALAPPDATA\T3 Fork"` then `.\t3.exe service install --base-dir "$env:LOCALAPPDATA\T3 Fork"`. To stop remote access too, run `.\t3.exe connect unlink --base-dir "$env:LOCALAPPDATA\T3 Fork"`.
