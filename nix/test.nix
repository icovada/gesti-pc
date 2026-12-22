# Test in VM del modulo NixOS: `nix build .#checks.x86_64-linux.nixos`
self:
{ pkgs, ... }:

pkgs.testers.runNixOSTest {
  name = "gesti-pc";

  nodes.client = { };

  nodes.machine = {
    imports = [ self.nixosModules.default ];

    services.gesti-pc = {
      enable = true;
      hostName = "machine";
      extraAllowedHosts = [ "localhost" ];
      # Il bot richiede un token valido e accesso a Internet.
      bot.enable = false;
      environmentFile = "/etc/gesti-pc.env";
      settings.TELEGRAM_SURVEY_CHAT_ID = "-100";
    };

    environment.etc."gesti-pc.env".text = ''
      TELEGRAM_BOT_TOKEN=123:test
      # Caratteri speciali per la shell: gesti-pc-manage non deve eseguire il file.
      TELEGRAM_OIDC_CLIENT_SECRET=abc)d&e|f
      VAPID_SUBJECT='mailto:pc@example.org'
    '';
  };

  testScript = ''
    start_all()
    machine.wait_for_unit("gesti-pc-web.service")
    machine.wait_for_unit("nginx.service")
    machine.wait_for_open_port(8000)

    machine.succeed("test -s /var/lib/gesti-pc/secret_key")
    machine.succeed("test -s /var/lib/gesti-pc/db.sqlite3")

    machine.succeed("curl -sf http://localhost/ | grep -i telegram")
    machine.succeed("curl -sf -o /dev/null http://localhost/admin/login/")
    machine.succeed("curl -sf -o /dev/null http://localhost/static/webapp/app.css")

    # Dall'esterno: porta 80 aperta, 8000 (gunicorn) e 443 chiuse.
    client.wait_for_unit("multi-user.target")
    client.succeed("curl -sf -o /dev/null http://machine/")
    client.fail("curl -sf --max-time 3 http://machine:8000/")
    client.fail("curl -sfk --max-time 3 https://machine/")


    machine.succeed("gesti-pc-manage diffsettings | grep -F \"SITE_URL = 'https://machine'\"")

    machine.succeed("gesti-pc-manage check")
    machine.succeed(
      """gesti-pc-manage shell -c "import os; print(os.environ['TELEGRAM_OIDC_CLIENT_SECRET'])" | grep -Fx 'abc)d&e|f'"""
    )
    machine.succeed(
      """gesti-pc-manage shell -c "import os; print(os.environ['VAPID_SUBJECT'])" | grep -Fx 'mailto:pc@example.org'"""
    )
    machine.succeed(
      "DJANGO_SUPERUSER_PASSWORD=pw gesti-pc-manage createsuperuser --noinput --username admin --email admin@example.org"
    )

    # nginx deve inoltrare a Django lo schema del proxy HTTPS a monte
    # (X-Forwarded-Proto), non il proprio "http": lo si legge nel log di gunicorn.
    client.succeed("curl -sf -o /dev/null -H 'X-Forwarded-Proto: https' http://machine/?da-proxy")
    client.succeed("curl -sf -o /dev/null http://machine/?diretto")
    machine.wait_until_succeeds(
        "journalctl -u gesti-pc-web | grep -F '/?da-proxy' | grep -F 'proto=https'", timeout=30
    )
    machine.wait_until_succeeds(
        "journalctl -u gesti-pc-web | grep -F '/?diretto' | grep -F 'proto=http'", timeout=30
    )
    machine.fail("journalctl -u gesti-pc-web | grep -F '/?diretto' | grep -F 'proto=https'")
  '';
}
