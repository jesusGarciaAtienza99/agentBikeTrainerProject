# Agent Bike Trainer

Base de conectividad de solo lectura con Strava. La autenticacion OAuth, el
almacenamiento de tokens y las llamadas a la API estan separados para poder
sustituir cada pieza sin acoplarla al futuro agente o a LangGraph.

## Credenciales

- `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET` y `STRAVA_REDIRECT_URI` son
  configuracion de la aplicacion y se leen desde el entorno.
- El `KeyringTokenStore` guarda access y refresh tokens en el almacen seguro
  del sistema operativo (Windows Credential Manager, macOS Keychain o el
  keyring configurado en Linux), nunca en el repositorio.
- `TokenStore` es el contrato de persistencia. Puede reemplazarse por otro
  backend sin cambiar el flujo OAuth ni el cliente de Strava.
- `RequestAuthenticator` es el contrato de autenticacion que consume el cliente
  API. Otra estrategia puede implementarlo sin cambiar las operaciones de
  Strava.

No guardes el client secret ni tokens en el codigo, archivos versionados o
prompts del LLM. Configura las tres variables de entorno antes de ejecutar la
aplicacion.

## Probar la conexion desde la consola

1. Crea una aplicacion en <https://www.strava.com/settings/api>.
2. En su configuracion, establece el dominio callback en `localhost`.
3. Configura las credenciales en PowerShell (sustituye los valores por los tuyos):

   ```powershell
   $env:STRAVA_CLIENT_ID = "tu_client_id"
   $env:STRAVA_CLIENT_SECRET = "tu_client_secret"
   $env:STRAVA_REDIRECT_URI = "http://localhost:8765/callback"
   ```

4. Desde la raiz del proyecto, ejecuta:

   ```powershell
   & .\.venv\Scripts\python.exe -m agent_bike_trainer
   ```

Se abrira Strava en el navegador para pedir el permiso minimo `activity:read`.
El programa espera el callback local, valida `state`, guarda los tokens en el
keyring y muestra las 10 actividades recientes. La primera ejecucion requiere
autorizacion; las siguientes reutilizan los tokens y renuevan el access token
cuando sea necesario. El listado incluye los IDs para poder consultar una
actividad concreta. `--reauthorize` borra los tokens locales y repite OAuth;
`--limit 20` cambia el numero de actividades mostradas.

Para ver todos los campos que Strava devuelve para una actividad, incluidos
potencia/pulso/cadencia agregados y esfuerzos, ejecuta:

```powershell
& .\.venv\Scripts\python.exe -m agent_bike_trainer --activity-id 123456
```

Para descargar tambien las series temporales (watts, heartrate, altitud, GPS,
etc.), añade `--streams`. Esto hace otra llamada a Strava y puede generar una
respuesta grande:

```powershell
& .\.venv\Scripts\python.exe -m agent_bike_trainer --activity-id 123456 --streams
```

Puedes instalar el comando `agent-bike-trainer` con `pip install -e .` y luego
ejecutarlo directamente desde la misma terminal donde configuraste las
variables de entorno.

La clase de cliente solo expone lectura por ahora:

- `list_activities()` devuelve resúmenes para descubrir actividades.
- `get_activity(id)` solicita el detalle y expone métricas de entreno como
  desnivel, potencia, pulso, cadencia, temperatura, calorías y `suffer_score`.
  También conserva la respuesta completa de Strava en `raw_data`, incluidos
  campos nuevos y esfuerzos por segmento.
- `get_activity_streams(id)` solicita series temporales como potencia, pulso,
  cadencia, velocidad, altitud y GPS. Es una llamada adicional por actividad y
  puede devolver muchos puntos.

Los streams y coordenadas GPS pueden ser datos sensibles. No envíes la respuesta
completa al LLM por defecto: selecciona solo las métricas necesarias para cada
análisis.

## Desarrollo

```powershell
& .\.venv\Scripts\python.exe -m pip install -e .
& .\.venv\Scripts\python.exe -m unittest discover -s tests
```
