"""Prueba manual con texto ficticio. Nunca guarda ni imprime la clave de API."""
import argparse
import getpass
import os
import sys
import httpx

def main():
    parser=argparse.ArgumentParser(description='Comprobar acceso NVIDIA con una pregunta ficticia.')
    parser.add_argument('--model',required=True,help='Identificador exacto copiado del ejemplo API de NVIDIA.')
    args=parser.parse_args()
    key=os.environ.get('NVIDIA_API_KEY') or getpass.getpass('Clave NVIDIA (entrada oculta, no se guarda): ')
    if not key.strip():
        print('Falta una clave.');return 1
    payload={'model':args.model,'messages':[
        {'role':'system','content':'Responde en español usando solamente el registro proporcionado. Si falta información, dilo. No diagnostiques ni recomiendes tratamientos.'},
        {'role':'user','content':'Registro ficticio: una actividad de paseo está programada para las 10:30. ¿A qué hora es el paseo?'}],
        'temperature':0.2,'max_tokens':300,'stream':False}
    try:
        with httpx.Client(timeout=45,follow_redirects=False) as client:
            r=client.post('https://integrate.api.nvidia.com/v1/chat/completions',headers={'Authorization':'Bearer '+key.strip()},json=payload)
        if r.status_code != 200:
            meanings={401:'Clave incorrecta, vencida o no válida para este servicio.',403:'Cuenta o modelo sin autorización.',404:'Modelo o endpoint no disponible.',429:'Límite de solicitudes o cuota alcanzados.'}
            print(f'HTTP {r.status_code}: '+meanings.get(r.status_code,'El proveedor no completó la consulta. Revisa su panel.'))
            return 1
        content=r.json()['choices'][0]['message'].get('content')
        if not isinstance(content,str) or not content.strip():
            print('Respuesta sin texto final. Revisa el ejemplo oficial y los parámetros de razonamiento del modelo.');return 1
        print('Conexión autorizada. Modelo:',args.model)
        print('Respuesta a datos ficticios:',content[:1500])
        print('Esto confirma una llamada; no garantiza gratuidad permanente ni exactitud en consultas clínicas.')
        return 0
    except (httpx.HTTPError,ValueError,KeyError,IndexError):
        print('No se pudo completar o interpretar la respuesta. No se guardó la clave.');return 1

if __name__=='__main__':sys.exit(main())
