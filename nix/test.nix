# Test in VM del modulo NixOS: `nix build .#checks.x86_64-linux.nixos`
self:
{ pkgs, ... }:

pkgs.testers.runNixOSTest {
  name = "gesti-pc";

  nodes.machine = {
    imports = [ self.nixosModules.default ];

    services.gesti-pc = {
      enable = true;
      hostName = "localhost";
      siteUrl = "http://localhost";
      nginx.enableACME = false;
      # Il bot richiede un token valido e accesso a Internet.
      bot.enable = false;
      environmentFile = "/etc/gesti-pc.env";
      settings.TELEGRAM_SURVEY_CHAT_ID = "-100";
    };

    environment.etc."gesti-pc.env".text = ''
      TELEGRAM_BOT_TOKEN=123:test
    '';
  };

  testScript = ''
    machine.wait_for_unit("gesti-pc-web.service")
    machine.wait_for_unit("nginx.service")
    machine.wait_for_open_port(8000)

    machine.succeed("test -s /var/lib/gesti-pc/secret_key")
    machine.succeed("test -s /var/lib/gesti-pc/db.sqlite3")

    machine.succeed("curl -sf http://localhost/ | grep -i telegram")
    machine.succeed("curl -sf -o /dev/null http://localhost/admin/login/")
    machine.succeed("curl -sf -o /dev/null http://localhost/static/webapp/app.css")

    machine.succeed("gesti-pc-manage check")
    machine.succeed(
      "DJANGO_SUPERUSER_PASSWORD=pw gesti-pc-manage createsuperuser --noinput --username admin --email admin@example.org"
    )
  '';
}
