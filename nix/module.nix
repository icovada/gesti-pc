self:
{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.services.gesti-pc;
  inherit (lib)
    mkEnableOption
    mkOption
    mkIf
    types
    ;

  stateDir = "/var/lib/gesti-pc";

  environment = {
    DJANGO_SECRET_KEY_FILE = "${stateDir}/secret_key";
    DATABASE_PATH = "${stateDir}/db.sqlite3";
    STATIC_ROOT = "${cfg.package}/share/gesti-pc/static";
    MEDIA_ROOT = "${stateDir}/media";
    SITE_URL = cfg.siteUrl;
    ALLOWED_HOSTS = lib.concatStringsSep "," ([ cfg.hostName ] ++ cfg.extraAllowedHosts);
    BEHIND_PROXY = if cfg.nginx.enable then "True" else "False";
    PYTHONDONTWRITEBYTECODE = "1";
  }
  // cfg.settings;

  serviceDefaults = {
    inherit environment;
    serviceConfig = {
      User = cfg.user;
      Group = cfg.group;
      WorkingDirectory = stateDir;
      EnvironmentFile = lib.optional (cfg.environmentFile != null) cfg.environmentFile;

      # Hardening
      NoNewPrivileges = true;
      PrivateTmp = true;
      PrivateDevices = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      ReadWritePaths = [ stateDir ];
      ProtectKernelTunables = true;
      ProtectKernelModules = true;
      ProtectControlGroups = true;
      RestrictSUIDSGID = true;
      LockPersonality = true;
      RestrictAddressFamilies = [
        "AF_UNIX"
        "AF_INET"
        "AF_INET6"
      ];
    };
  };

  # Config gunicorn in un file: nelle righe di ExecStart systemd interpreta i "%".
  # Nel log di accesso: IP reale del client e schema visto dal proxy HTTPS a monte.
  gunicornConfig = pkgs.writeText "gunicorn.conf.py" ''
    access_log_format = '%({x-forwarded-for}i)s %(t)s "%(r)s" %(s)s %(b)s "%(a)s" proto=%({x-forwarded-proto}i)s'
  '';

  # `gesti-pc-manage <comando>`: manage.py con lo stesso ambiente dei servizi.
  # Da root carica l'environmentFile e scende all'utente del servizio.
  manageScript = pkgs.writeShellScriptBin "gesti-pc-manage" ''
    set -euo pipefail
    ${lib.concatStringsSep "\n" (
      lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}") environment
    )}
    ${lib.optionalString (cfg.environmentFile != null) ''
      if [ -r ${lib.escapeShellArg cfg.environmentFile} ]; then
        # Letto come righe KEY=valore (come l'EnvironmentFile di systemd), non come
        # codice shell: i valori possono contenere ) & ; $ senza virgolette.
        # Righe vuote e commenti (# o ;) ignorati; virgolette esterne tolte.
        while IFS= read -r line || [ -n "$line" ]; do
          line="''${line%$'\r'}"
          [[ $line =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=[[:space:]]*(.*)$ ]] || continue
          key="''${BASH_REMATCH[1]}"
          val="''${BASH_REMATCH[2]}"
          val="''${val%"''${val##*[![:space:]]}"}"
          case "$val" in
            \"*\" | \'*\') val="''${val:1:-1}" ;;
          esac
          export "$key=$val"
        done < ${lib.escapeShellArg cfg.environmentFile}
      fi
    ''}
    cd ${stateDir}
    if [ "$(id -u)" = 0 ]; then
      exec ${pkgs.util-linux}/bin/runuser -u ${cfg.user} -- ${lib.getExe cfg.package} "$@"
    fi
    exec ${lib.getExe cfg.package} "$@"
  '';
in
{
  options.services.gesti-pc = {
    enable = mkEnableOption "gesti-pc (web app Django + bot Telegram)";

    package = mkOption {
      type = types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "gesti-pc.packages.\${system}.default";
      description = "Pacchetto gesti-pc da usare.";
    };

    hostName = mkOption {
      type = types.str;
      example = "pc.example.org";
      description = "Nome host pubblico (virtual host nginx, ALLOWED_HOSTS).";
    };

    siteUrl = mkOption {
      type = types.str;
      default = "https://${cfg.hostName}";
      defaultText = lib.literalExpression ''"https://''${config.services.gesti-pc.hostName}"'';
      description = ''
        URL base del sito (SITE_URL), usato per i link di login, i QR dei badge e la
        Mini App. Mini App e "Accedi con Telegram" funzionano solo in HTTPS.
      '';
    };

    extraAllowedHosts = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Host aggiuntivi in ALLOWED_HOSTS.";
    };

    listenAddress = mkOption {
      type = types.str;
      default = "127.0.0.1";
      description = "Indirizzo su cui ascolta gunicorn.";
    };

    port = mkOption {
      type = types.port;
      default = 8000;
      description = "Porta su cui ascolta gunicorn.";
    };

    workers = mkOption {
      type = types.ints.positive;
      default = 3;
      description = "Numero di worker gunicorn.";
    };

    bot.enable = mkOption {
      type = types.bool;
      default = true;
      description = "Avvia il bot Telegram (`manage.py runbot`).";
    };

    settings = mkOption {
      type = types.attrsOf types.str;
      default = { };
      example = {
        TELEGRAM_SURVEY_CHAT_ID = "-1001234567890";
        TELEGRAM_SURVEY_THREAD_ID = "5";
        ALLERTALOM_COMUNE_ISTAT = "108055";
        VAPID_PUBLIC_KEY = "B...";
        VAPID_SUBJECT = "mailto:admin@example.org";
      };
      description = ''
        Variabili d'ambiente non segrete (vedi `.env.example`).
        I segreti vanno in {option}`environmentFile`: finirebbero nel Nix store.
      '';
    };

    environmentFile = mkOption {
      type = types.nullOr types.path;
      default = null;
      example = "/run/secrets/gesti-pc.env";
      description = ''
        File `KEY=valore` con i segreti, letto da systemd: `TELEGRAM_BOT_TOKEN`,
        `TELEGRAM_OIDC_CLIENT_SECRET`, `VAPID_PRIVATE_KEY`, ...
        Usare un path stringa (non un path Nix) per non copiarlo nello store.
      '';
    };

    user = mkOption {
      type = types.str;
      default = "gesti-pc";
      description = "Utente dei servizi.";
    };

    group = mkOption {
      type = types.str;
      default = "gesti-pc";
      description = "Gruppo dei servizi.";
    };

    nginx = {
      enable = mkOption {
        type = types.bool;
        default = true;
        description = "Configura un virtual host nginx come reverse proxy (con i file statici).";
      };
      openFirewall = mkOption {
        type = types.bool;
        default = true;
        description = "Apre nel firewall la porta 80, su cui nginx riceve dal proxy HTTPS a monte.";
      };
    };
  };

  config = mkIf cfg.enable {
    users.users.${cfg.user} = {
      isSystemUser = true;
      group = cfg.group;
      home = stateDir;
    };
    users.groups.${cfg.group} = { };

    systemd.tmpfiles.settings."10-gesti-pc" = {
      ${stateDir}.d = {
        user = cfg.user;
        group = cfg.group;
        mode = "0750";
      };
      "${stateDir}/media".d = {
        user = cfg.user;
        group = cfg.group;
        mode = "0750";
      };
    };

    environment.systemPackages = [ manageScript ];

    # Genera la SECRET_KEY al primo avvio e applica le migrazioni.
    systemd.services.gesti-pc-setup = lib.recursiveUpdate serviceDefaults {
      description = "gesti-pc: secret key e migrazioni del database";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ];
      restartTriggers = [ cfg.package ];
      script = ''
        if [ ! -s ${stateDir}/secret_key ]; then
          (umask 077; ${pkgs.openssl}/bin/openssl rand -base64 48 > ${stateDir}/secret_key)
        fi
        ${lib.getExe cfg.package} migrate --noinput
      '';
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
      };
    };

    systemd.services.gesti-pc-web = lib.recursiveUpdate serviceDefaults {
      description = "gesti-pc: web app (gunicorn)";
      wantedBy = [ "multi-user.target" ];
      requires = [ "gesti-pc-setup.service" ];
      after = [
        "network.target"
        "gesti-pc-setup.service"
      ];
      serviceConfig = {
        ExecStart = lib.concatStringsSep " " [
          "${cfg.package}/bin/gesti-pc-gunicorn"
          "--bind ${cfg.listenAddress}:${toString cfg.port}"
          "--workers ${toString cfg.workers}"
          "--config ${gunicornConfig}"
          "--access-logfile -"
          "--no-control-socket"
        ];
        Restart = "on-failure";
      };
    };

    systemd.services.gesti-pc-bot = mkIf cfg.bot.enable (
      lib.recursiveUpdate serviceDefaults {
        description = "gesti-pc: bot Telegram";
        wantedBy = [ "multi-user.target" ];
        requires = [ "gesti-pc-setup.service" ];
        wants = [ "network-online.target" ];
        after = [
          "network-online.target"
          "gesti-pc-setup.service"
        ];
        serviceConfig = {
          ExecStart = "${lib.getExe cfg.package} runbot";
          Restart = "always";
          RestartSec = 10;
        };
      }
    );

    networking.firewall.allowedTCPPorts = mkIf (cfg.nginx.enable && cfg.nginx.openFirewall) ([ 80 ]);

    services.nginx = mkIf cfg.nginx.enable {
      enable = true;
      recommendedGzipSettings = lib.mkDefault true;
      # L'HTTPS lo termina il proxy a monte: si inoltra il suo X-Forwarded-Proto
      # (o lo schema della richiesta, se manca) così Django sa che il sito è HTTPS.
      appendHttpConfig = ''
        map $http_x_forwarded_proto $gesti_pc_forwarded_proto {
          default $http_x_forwarded_proto;
          "" $scheme;
        }
      '';
      virtualHosts.${cfg.hostName} = {
        locations."/static/" = {
          alias = "${cfg.package}/share/gesti-pc/static/";
          extraConfig = ''
            expires 7d;
          '';
        };
        locations."/" = {
          proxyPass = "http://${cfg.listenAddress}:${toString cfg.port}";
          recommendedProxySettings = false;
          extraConfig = ''
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto $gesti_pc_forwarded_proto;
          '';
        };
      };
    };
  };
}
