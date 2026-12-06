# Simulación: cmf_chile

Decisor: openai-decisions. Análisis: claude-opus-5-5 effort high.

## Escenarios

| Escenario | Rol | Importancia | Completado | Herramientas en orden |
|---|---|---|---|---|
| verificar_empresa_fiscalizada | ciudadano | alta | sí | buscar_entidad > ver_ficha_entidad |
| verificar_banco_autorizado | ciudadano | alta | sí | buscar_entidad > ver_ficha_entidad |
| verificar_corredor_bolsa | ciudadano | alta | sí | buscar_entidad > ver_ficha_entidad > ver_sanciones_entidad |
| revisar_alertas_ciudadanas | ciudadano | alta | sí | (ninguna) > (ninguna) |
| contacto_entidad | ciudadano | media | sí | buscar_entidad > ver_ficha_entidad |
| conoce_tus_seguros | ciudadano | media | sí | (ninguna) > (ninguna) |
| conoce_tu_deuda | ciudadano | media | sí | (ninguna) > (ninguna) |
| acreencias_bancarias | ciudadano | media | sí | (ninguna) > (ninguna) |
| tramite_atencion_en_linea | ciudadano | baja | sí | (ninguna) > (ninguna) |
| seguros_temporales | ciudadano | baja | sí | (ninguna) > (ninguna) |
| hechos_recientes_mercado | inversionista_analista | alta | sí | hechos_esenciales_recientes |
| dividendos_recientes | inversionista_analista | media | sí | hechos_esenciales_recientes > (ninguna) |
| hechos_empresa_ultimo_anio | inversionista_analista | alta | sí | buscar_entidad > ver_hechos_esenciales_entidad |
| hechos_empresa_rango_fechas | inversionista_analista | media | sí | buscar_entidad > ver_hechos_esenciales_entidad |
| cambios_administracion_empresa | inversionista_analista | media | sí | buscar_entidad > ver_hechos_esenciales_entidad > ver_directores_entidad |
| busqueda_global_hechos | inversionista_analista | media | sí | ver_hechos_esenciales_entidad > ver_hechos_esenciales_entidad |
| suscripcion_hechos | inversionista_analista | baja | sí | (ninguna) |
| mayores_accionistas_actual | inversionista_analista | alta | sí | buscar_entidad > ver_mayores_accionistas |
| evolucion_accionistas | inversionista_analista | media | sí | buscar_entidad > ver_mayores_accionistas > ver_mayores_accionistas |
| lista_completa_accionistas | inversionista_analista | baja | sí | buscar_entidad > (ninguna) |
| directorio_empresa | inversionista_analista | media | sí | buscar_entidad > ver_directores_entidad |
| sanciones_entidad | inversionista_analista | alta | sí | buscar_entidad > ver_sanciones_entidad |
| ultimas_sanciones_cmf | inversionista_analista | alta | sí | listar_sanciones_cmf |
| sancion_persona_o_auditora | inversionista_analista | media | sí | listar_sanciones_cmf > (ninguna) |
| due_diligence_emisor | inversionista_analista | alta | sí | buscar_entidad > ver_ficha_entidad > ver_mayores_accionistas > ver_directores_entidad > ver_hechos_esenciales_entidad > ver_sanciones_entidad |
| listar_emisores_vigentes | inversionista_analista | media | sí | buscar_entidad |
| listar_clasificadoras_riesgo | inversionista_analista | baja | sí | buscar_entidad |
| entidades_no_vigentes | inversionista_analista | baja | sí | buscar_entidad |
| estados_financieros_emisor | inversionista_analista | alta | sí | buscar_entidad > (ninguna) |
| valor_cuota_fondo_mutuo | inversionista_analista | media | sí | (ninguna) > (ninguna) > (ninguna) |
| rentabilidad_fondos_administradora | inversionista_analista | media | sí | (ninguna) > (ninguna) > (ninguna) |
| prospectos_opas_emisor | inversionista_analista | baja | sí | buscar_entidad > (ninguna) |
| estadisticas_best | inversionista_analista | baja | sí | (ninguna) |
| comunicados_normativos | inversionista_analista | baja | sí | (ninguna) > (ninguna) |
| reportar_informacion_supervisa | supervisado | media | sí | (ninguna) |
| calendario_plazos | supervisado | media | sí | (ninguna) |
| registro_fintec | supervisado | baja | sí | (ninguna) > (ninguna) |
| verificar_propia_ficha | supervisado | baja | sí | buscar_entidad > ver_ficha_entidad > ver_directores_entidad |

## Herramientas

| Herramienta | Usos | Escenarios | Falló | Recomendación preliminar |
|---|---:|---|---|---|
| buscar_entidad | 19 | verificar_empresa_fiscalizada, verificar_banco_autorizado, verificar_corredor_bolsa, contacto_entidad, hechos_empresa_ultimo_anio, hechos_empresa_rango_fechas, cambios_administracion_empresa, mayores_accionistas_actual, evolucion_accionistas, lista_completa_accionistas, directorio_empresa, sanciones_entidad, due_diligence_emisor, listar_emisores_vigentes, listar_clasificadoras_riesgo, entidades_no_vigentes, estados_financieros_emisor, prospectos_opas_emisor, verificar_propia_ficha | no | mantener: aparece en un caso alto o en varios escenarios |
| ver_ficha_entidad | 6 | verificar_empresa_fiscalizada, verificar_banco_autorizado, verificar_corredor_bolsa, contacto_entidad, due_diligence_emisor, verificar_propia_ficha | no | mantener: aparece en un caso alto o en varios escenarios |
| ver_hechos_esenciales_entidad | 6 | hechos_empresa_ultimo_anio, hechos_empresa_rango_fechas, cambios_administracion_empresa, busqueda_global_hechos, due_diligence_emisor | no | mantener: aparece en un caso alto o en varios escenarios |
| ver_directores_entidad | 4 | cambios_administracion_empresa, directorio_empresa, due_diligence_emisor, verificar_propia_ficha | no | mantener: aparece en un caso alto o en varios escenarios |
| ver_mayores_accionistas | 4 | mayores_accionistas_actual, evolucion_accionistas, due_diligence_emisor | no | mantener: aparece en un caso alto o en varios escenarios |
| ver_sanciones_entidad | 3 | verificar_corredor_bolsa, sanciones_entidad, due_diligence_emisor | no | mantener: aparece en un caso alto o en varios escenarios |
| hechos_esenciales_recientes | 2 | hechos_recientes_mercado, dividendos_recientes | no | mantener: aparece en un caso alto o en varios escenarios |
| listar_sanciones_cmf | 2 | ultimas_sanciones_cmf, sancion_persona_o_auditora | no | mantener: aparece en un caso alto o en varios escenarios |

## Herramientas faltantes o dudosas

Falta herramienta: el decisor indicó que ninguna del catálogo sirve. Cobertura dudosa: confianza menor a 0.6.

| Tipo | Escenario | Rol | Importancia | Paso | Herramienta elegida | Confianza |
|---|---|---|---|---|---|---:|
| falta herramienta | revisar_alertas_ciudadanas | ciudadano | alta | Ir a la sección Alertas ciudadanas desde la portada | - | 0.94 |
| falta herramienta | revisar_alertas_ciudadanas | ciudadano | alta | Buscar si la empresa o persona aparece en las alertas publicadas | - | 1.00 |
| falta herramienta | conoce_tus_seguros | ciudadano | media | Ir al servicio Conoce tus seguros | - | 0.99 |
| falta herramienta | conoce_tus_seguros | ciudadano | media | Indicar si consulta por sí mismo, como heredero o como representante legal, e ingresar la solicitud | - | 0.99 |
| falta herramienta | conoce_tu_deuda | ciudadano | media | Ir al servicio Conoce tu deuda desde la portada | - | 0.94 |
| falta herramienta | conoce_tu_deuda | ciudadano | media | Realizar la consulta de su deuda en ese servicio | - | 0.96 |
| falta herramienta | acreencias_bancarias | ciudadano | media | Ir al buscador de acreencias bancarias | - | 0.90 |
| falta herramienta | acreencias_bancarias | ciudadano | media | Consultar si existen acreencias a su nombre | - | 0.89 |
| falta herramienta | tramite_atencion_en_linea | ciudadano | baja | Entrar a Atención en línea desde la sección Si eres ciudadano | - | 0.97 |
| falta herramienta | tramite_atencion_en_linea | ciudadano | baja | Ingresar el trámite correspondiente | - | 0.97 |
| falta herramienta | seguros_temporales | ciudadano | baja | Abrir la sección Temporales en regiones de la portada | - | 0.92 |
| falta herramienta | seguros_temporales | ciudadano | baja | Leer la orientación sobre los trámites de seguros | - | 0.97 |
| falta herramienta | dividendos_recientes | inversionista_analista | media | Abrir el documento del hecho que le interesa para leer el detalle | - | 0.69 |
| cobertura dudosa | busqueda_global_hechos | inversionista_analista | media | Abrir el buscador general de hechos esenciales | ver_hechos_esenciales_entidad | 0.47 |
| cobertura dudosa | busqueda_global_hechos | inversionista_analista | media | Elegir tipo de entidad, fechas y materia, y resolver el captcha de imagen para consultar | ver_hechos_esenciales_entidad | 0.48 |
| falta herramienta | suscripcion_hechos | inversionista_analista | baja | Ir al enlace de suscripción y acceso de suscriptores a Hechos Esenciales | - | 0.99 |
| falta herramienta | lista_completa_accionistas | inversionista_analista | baja | Abrir la pestaña Lista de Accionistas de la ficha del emisor | - | 0.91 |
| falta herramienta | sancion_persona_o_auditora | inversionista_analista | media | Descargar la resolución encontrada para leer su contenido | - | 0.76 |
| falta herramienta | estados_financieros_emisor | inversionista_analista | alta | Abrir la pestaña Información Financiera y elegir el período y el tipo de norma | - | 1.00 |
| falta herramienta | valor_cuota_fondo_mutuo | inversionista_analista | media | Abrir la consulta de patrimonio, rentabilidad, partícipes y valor cuota de fondos mutuos | - | 0.96 |
| falta herramienta | valor_cuota_fondo_mutuo | inversionista_analista | media | Elegir periodicidad, tipo de consulta, administradora y fecha | - | 0.89 |
| falta herramienta | valor_cuota_fondo_mutuo | inversionista_analista | media | Descargar el resultado en Excel | - | 0.98 |
| falta herramienta | rentabilidad_fondos_administradora | inversionista_analista | media | Elegir periodicidad mensual y consulta por fecha en la consulta de fondos mutuos | - | 0.96 |
| falta herramienta | rentabilidad_fondos_administradora | inversionista_analista | media | Filtrar por administradora, tipo de fondo y moneda | - | 0.46 |
| falta herramienta | rentabilidad_fondos_administradora | inversionista_analista | media | Descargar y revisar el resultado | - | 1.00 |
| falta herramienta | prospectos_opas_emisor | inversionista_analista | baja | Abrir la pestaña de Prospectos Bonos Corporativos u OPAS de la ficha del emisor | - | 0.78 |
| falta herramienta | estadisticas_best | inversionista_analista | baja | Abrir la noticia de nuevas estadísticas en BEST+ desde la portada | - | 1.00 |
| falta herramienta | comunicados_normativos | inversionista_analista | baja | Revisar la sección Actualidad de la portada | - | 0.89 |
| falta herramienta | comunicados_normativos | inversionista_analista | baja | Abrir el comunicado de interés | - | 0.80 |
| falta herramienta | reportar_informacion_supervisa | supervisado | media | Ir a CMF Supervisa desde la sección Si eres supervisado | - | 0.96 |
| falta herramienta | calendario_plazos | supervisado | media | Abrir el Calendario de plazos | - | 0.88 |
| falta herramienta | registro_fintec | supervisado | baja | Leer la información de la Ley Fintec y del Registro de Prestadores de Servicios Financieros | - | 0.97 |
| falta herramienta | registro_fintec | supervisado | baja | Ir al registro para iniciar la inscripción | - | 1.00 |
