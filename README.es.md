# vpsdoctor-mcp

[Read in English](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/README.md)

Un servidor [MCP](https://modelcontextprotocol.io) para cuidar de un VPS con Linux desde Claude Code, Claude Desktop, Cursor o cualquier otro cliente MCP. Funciona por SSH y no deja nada en marcha en el servidor.

Preguntas «¿cómo va el servidor?» y te dice primero lo que necesita atención: un servicio parado, un disco que se llena, un certificado a punto de caducar, una copia de seguridad que no se hizo. Preguntas por qué, y lee los logs. Le pides que reinicie nginx, y antes te pide que lo confirmes.

## Por qué es seguro

Un cliente de IA con una consola en tu servidor puede hacer cualquier cosa, incluida la que un desconocido escriba en un log para que la lea. Este nunca tiene una consola:

- **Un conjunto cerrado de scripts.** En el servidor solo puede ejecutar los scripts de bash de [`scripts/`](https://github.com/miguelmartt/vpsdoctor-mcp/tree/main/scripts). Los instalas tú, y ninguno acepta un comando como argumento.
- **Una clave que no abre nada más.** Su clave SSH está atada a un programa pequeño que solo deja pasar esos scripts: ni consola, ni copia de ficheros, ni túneles.
- **Un usuario sin privilegios.** Puede ejecutar esos scripts como root gracias a una regla de `sudo` que los enumera uno a uno, y nada más.
- **Cada cambio lleva una confirmación.** Solo hay dos: reiniciar un servicio y desbanear una IP. Si tu cliente puede mostrarte una pregunta, solo tú puedes contestarla; si no puede, hacen falta dos llamadas, y el modelo tiene que preguntarte entre una y otra. [Así funciona](#confirmar-un-cambio).
- **Una lista de servicios en cada lado.** Para leer los logs de un servicio o reiniciarlo, tiene que estar en las dos: la de tu ordenador y la del servidor.

## Qué hace

| Herramienta | Qué obtienes |
|---|---|
| `vps_status` | Lo que necesita atención y los datos en que se basa: servicios, unidades fallidas, discos, memoria, carga, procesos que más gastan, certificados TLS, fail2ban y la última copia de seguridad |
| `vps_service_logs` | Las últimas líneas de un servicio o contenedor, del journal y de sus ficheros de errores |
| `vps_updates` | Actualizaciones pendientes, cuáles son de seguridad, si se instalan solas y si hay que reiniciar el servidor |
| `vps_ssh_activity` | Quién ha entrado por SSH en las últimas 24 horas, los intentos fallidos y los ajustes de sshd que más importan |
| `vps_open_ports` | Los puertos en los que escucha el servidor, el programa que hay detrás de cada uno y lo que deja pasar el cortafuegos |
| `vps_disk_usage` | Las carpetas y los ficheros más grandes |
| `vps_docker` | Los contenedores: estado, salud, reinicios, puertos, CPU y memoria |
| `vps_timers` | Los temporizadores de systemd: cuándo se ejecutaron, cuándo les toca y cómo acabaron |
| `vps_list_banned_ips` | Las IP baneadas por fail2ban |
| `vps_restart_service` | Reinicia un servicio o contenedor cuando lo confirmas. Antes comprueba la configuración de nginx, Apache, PHP-FPM, HAProxy y sshd |
| `vps_unban_ip` | Desbanea una IP cuando lo confirmas |

También hay un prompt, `server_review`, que pasa por todas las comprobaciones y resume qué hay que hacer. En Claude Code es `/mcp__vpsdoctor__server_review`.

## Instalación

El servidor necesita systemd y sudo. Las pruebas lo instalan en Debian 12 y 13, Ubuntu 22.04, 24.04 y 26.04, y AlmaLinux 9 y 10. Tu ordenador puede ser Linux, macOS o Windows; los comandos de abajo también funcionan en PowerShell.

### 1. En tu ordenador

Instala el programa con [uv](https://docs.astral.sh/uv/getting-started/installation/) (o con pipx: `pipx install` y la misma dirección), crea una clave solo para esto y copia los scripts al servidor:

```bash
uv tool install git+https://github.com/miguelmartt/vpsdoctor-mcp@v0.3.0
ssh-keygen -t ed25519 -f "$HOME/.ssh/vpsdoctor-mcp"
vpsdoctor-mcp scripts
cp "$HOME/.ssh/vpsdoctor-mcp.pub" vpsdoctor-scripts-0.3.0/key.pub
scp -r vpsdoctor-scripts-0.3.0 tu-usuario@tu-vps:
```

Cuando `ssh-keygen` pida una contraseña para la clave, pulsa Intro: el programa la usa solo, sin nadie delante para escribirla.

### 2. En el servidor

Lee `install.sh`, ejecútalo como root y apunta de qué servicios quieres cuidar:

```bash
sudo bash vpsdoctor-scripts-0.3.0/install.sh --public-key-file vpsdoctor-scripts-0.3.0/key.pub
sudo nano /opt/vpsdoctor-mcp/allowed_services.conf
```

`install.sh` crea el usuario `vpsdoctor-mcp`, deja los scripts en `/opt/vpsdoctor-mcp`, escribe la regla de `sudo`, da paso a tu clave y comprueba que todo funciona. Después puedes borrar `vpsdoctor-scripts-0.3.0`, allí y en tu ordenador. En `allowed_services.conf` va un servicio por línea: `nginx`, `docker:web` si es un contenedor, o `postgresql read-only` si no se debe reiniciar nunca.

Si quieres que vigile tu última copia de seguridad, certificados que no sean de Let's Encrypt o los logs de tus propios programas, copia `config.sh.example` como `config.sh` en esa carpeta y rellénalo.

### 3. Tus ajustes

Guárdalos en un fichero, por ejemplo `vps.env`:

```bash
VPS_HOST=tu-vps
VPS_USER=vpsdoctor-mcp
VPS_SSH_KEY_PATH=~/.ssh/vpsdoctor-mcp
ALLOWED_SERVICES=nginx,mariadb
```

Y pruébalos:

```bash
vpsdoctor-mcp --env-file vps.env check
```

Si tu ordenador todavía no conoce el servidor, te enseña su huella, para que la compares con la que mostró `install.sh`. Después comprueba la conexión, los scripts, la clave y los servicios, y dice cómo arreglar lo que esté mal.

### 4. Tu cliente de IA

En Claude Code:

```bash
claude mcp add --scope user vpsdoctor '--' vpsdoctor-mcp --env-file /ruta/completa/vps.env
```

Las comillas son por PowerShell, que puede comerse un `--` suelto.

En Claude Desktop, Cursor y otros clientes con un fichero JSON:

```json
{
  "mcpServers": {
    "vpsdoctor": {
      "command": "vpsdoctor-mcp",
      "args": ["--env-file", "/ruta/completa/vps.env"]
    }
  }
}
```

Si el cliente dice que no encuentra `vpsdoctor-mcp`, escribe su ruta completa: está en la carpeta que muestra `uv tool dir --bin`. Los ajustes también pueden ir en `env`, sin fichero, como en [este ejemplo](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/examples/claude_desktop_config.json).

## Confirmar un cambio

- **Si tu cliente puede preguntarte** (en MCP se llama elicitation, y Claude Code lo tiene), la pregunta aparece en tu pantalla, con el servicio y el servidor. El modelo no puede contestarla por ti, y no hay código para saltársela.
- **Si no puede**, la primera llamada no cambia nada. Devuelve un código que sirve una vez, durante cinco minutos y solo para ese mismo cambio, y el modelo tiene que preguntarte antes de volver a llamar con el código. Eso garantiza que hay dos pasos, pero nadie puede comprobar que el modelo te ha preguntado de verdad.

Para aceptar cambios solo desde clientes que puedan preguntarte, pon `VPS_CONFIRM=person`. Para descartar cualquier cambio, pon `VPS_READ_ONLY=true`: las dos herramientas que los hacen desaparecen.

## Ajustes

| Variable | Por defecto | Qué es |
|---|---|---|
| `VPS_HOST` | obligatoria | La dirección del servidor: un nombre o una IP, no un alias de `~/.ssh/config` |
| `VPS_USER` | obligatoria | `vpsdoctor-mcp`, el usuario que crea `install.sh` |
| `VPS_SSH_KEY_PATH` | obligatoria | Su clave privada, en tu ordenador |
| `ALLOWED_SERVICES` | `nginx` | Los servicios que puede consultar y reiniciar, separados por comas |
| `READ_ONLY_SERVICES` | ninguno | Los que puede consultar pero nunca reiniciar |
| `VPS_READ_ONLY` | `false` | `true` quita todo lo que cambia algo en el servidor |
| `VPS_CONFIRM` | `auto` | `person` solo acepta cambios de clientes que puedan preguntarte |
| `VPS_PORT` | `22` | El puerto de SSH |
| `VPS_KNOWN_HOSTS` | `~/.ssh/known_hosts` | Dónde están las claves de los servidores que conoces |
| `SCRIPTS_DIR` | `/opt/vpsdoctor-mcp` | La carpeta de los scripts en el servidor |
| `SSH_CONNECT_TIMEOUT` | `10` | Segundos que espera la conexión |
| `COMMAND_TIMEOUT` | `20` | Segundos que espera a un script. Los lentos tienen más |
| `VPS_SERVERS` | ninguno | Los nombres de tus servidores, si tienes varios |

Una variable vacía cuenta como si no estuviera, menos en las dos listas de servicios, donde significa ninguno. Si una variable está en el fichero y en el entorno, gana la del entorno.

### Varios servidores

Dale un nombre a cada uno y termina con él las variables que solo sean de ese servidor. Las demás valen para todos, menos `VPS_HOST`, que cada servidor debe tener la suya:

```bash
VPS_SERVERS=web,db
VPS_HOST_WEB=web.example.com
VPS_HOST_DB=db.example.com
VPS_USER=vpsdoctor-mcp
VPS_SSH_KEY_PATH=~/.ssh/vpsdoctor-mcp
ALLOWED_SERVICES=nginx
ALLOWED_SERVICES_DB=postgresql
VPS_READ_ONLY_DB=true
```

## Lo que conviene saber

- **Lo que lee llega a tu proveedor de IA.** Los logs de tus servicios pueden llevar direcciones, nombres o cualquier otra cosa que escriban tus programas.
- **Un log puede intentar engañar al modelo**, porque parte de lo que dice lo ha escrito quien visita tu servidor. Las herramientas avisan al modelo, pero lo que de verdad te protege es que puede hacer poco: dos tipos de cambios, dentro de tus listas, y los confirmas tú.
- **La confirmación ocurre en tu ordenador.** Quien robe la clave privada no puede abrir una consola, pero sí ejecutar estos scripts, reinicios incluidos. En el servidor, marca como `read-only` lo que no se deba reiniciar nunca.
- **No habla con servidores que no conoce.** Si la clave del servidor no está en `known_hosts`, o ha cambiado, no hay conexión.
- **Cada cambio queda apuntado**, en el log que guarda tu cliente de sus servidores MCP y en el propio servidor: `journalctl -t vpsdoctor-mcp`.
- **No hay telemetría.** La única conexión que hace es la de SSH.

## Actualizar

Actualiza el programa y, después, los scripts del servidor:

```bash
uv tool install --force git+https://github.com/miguelmartt/vpsdoctor-mcp@v0.3.0
vpsdoctor-mcp scripts
scp -r vpsdoctor-scripts-0.3.0 tu-usuario@tu-vps:
ssh -t tu-usuario@tu-vps "sudo bash vpsdoctor-scripts-0.3.0/install.sh"
```

`install.sh` conserva tu clave, tus servicios y tu `config.sh`. `vpsdoctor-mcp check` te dice si los dos lados tienen la misma versión. Si vienes de la 0.2.1, lee antes [qué cambia](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/CHANGELOG.md) (en inglés).

## Desinstalar

En el servidor:

```bash
sudo rm /etc/sudoers.d/vpsdoctor-mcp
sudo rm -r /opt/vpsdoctor-mcp
sudo userdel vpsdoctor-mcp
sudo rm -r /home/vpsdoctor-mcp
```

En tu ordenador, `uv tool uninstall vpsdoctor-mcp`.

## Contribuir

Ideas, problemas y cambios son bienvenidos. [CONTRIBUTING.md](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/CONTRIBUTING.md) explica (en inglés) cómo añadir una herramienta y cómo pasar las pruebas, que lo instalan todo en servidores desechables con Docker.

## Parte de la línea open source de VerticeDev

Proyecto hermano: [`vertice-automations`](https://github.com/miguelmartt/vertice-automations), automatizaciones autoalojadas en forma de pequeños servicios de Python. Uno de ellos, VertiGuard, envía alertas y tiene un bot de Telegram para este mismo tipo de servidor.

## Licencia

MIT. Está en [LICENSE](https://github.com/miguelmartt/vpsdoctor-mcp/blob/main/LICENSE).
