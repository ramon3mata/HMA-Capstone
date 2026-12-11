import { pt } from './portuguese.js';

const en = {
  'El documento de Meta venció o ya no está disponible.': 'The Meta document expired or is no longer available.',
  'El administrador debe configurar el acceso a documentos de Meta.': 'An administrator must configure Meta document access.',
  'No se pudo descargar el documento. Intenta de nuevo.': 'Could not download the document. Try again.',
  'Documento bloqueado por contenido activo.': 'Document blocked because it contains active content.',
  'El documento supera el límite de 10 MiB o no es PDF/DOCX.': 'The document exceeds 10 MiB or is not PDF/DOCX.',
  'Sin leer': 'Unread',
  'Preferencias': 'Preferences',
  'Notificaciones de escritorio': 'Desktop notifications',
  'Notificar mensajes nuevos': 'Notify for new messages',
  'Mostrar vistas previas en notificaciones': 'Show notification previews',
  'Las vistas previas están desactivadas de forma predeterminada.': 'Notification previews are off by default.',
  'Buscar conversaciones': 'Search conversations',
  'Buscar en la conversación': 'Search this conversation',
  'No hay conversaciones que coincidan.': 'No matching conversations.',
  'Cerrar conversación': 'Close conversation',
  'Notas del cliente': 'Customer notes',
  'Notas operativas privadas; no se envían a la IA.': 'Private operational notes; never sent to AI.',
  'Guardar notas': 'Save notes',
  'Guardando...': 'Saving...',
  'Notas guardadas.': 'Notes saved.',
  'No se pudieron cargar las notas.': 'Could not load notes.',
  'No se pudieron guardar las notas.': 'Could not save notes.',
  'Copiar respuesta': 'Copy response',
  'Respuesta copiada.': 'Response copied.',
  'No se pudo copiar la respuesta.': 'Could not copy the response.',
  'No se pudieron guardar las preferencias.': 'Could not save preferences.',
  'Servicio RAG': 'RAG service',
  'Modelo sin verificar': 'Model unverified',
  'RAG conectado; modelo sin verificar.': 'RAG connected; model health unverified.',
  'Descargando documento...': 'Downloading document...',
  'Aceptado por Meta': 'Accepted by Meta',
  'Enviado': 'Sent',
  'Entregado': 'Delivered',
  'Leído': 'Read',
  'Error de entrega': 'Delivery failed',
  'Envío sin confirmar': 'Send unconfirmed',
  'Pendiente': 'Pending',
  'No se pudo entregar el mensaje. No se reenviará automáticamente.': 'Message could not be delivered. It will not be resent automatically.',
  'El envío de archivos no está disponible con Meta.': 'Sending attachments is unavailable with Meta.',
  'Meta aceptó el mensaje, pero no se pudo completar el aprendizaje.': 'Meta accepted the message, but learning could not be completed.',
  'SIMULACIÓN: IA y envíos de prueba; ningún mensaje real.': 'SIMULATION: test AI and sends; no real messages.',
  'Perfil del cliente': 'Customer profile',
  'Categorías': 'Categories',
  'Intereses activos': 'Active interests',
  'Programas de interés': 'Programs of interest',
  'Sin datos registrados': 'No recorded data',
  'No contactar': 'Do not contact',
  'Sin baja registrada; consentimiento no confirmado.': 'No opt-out recorded; consent not confirmed.',
  'No se pudo cargar el perfil.': 'Could not load the profile.',
  'Abrir documento': 'Open document',
  'Abriendo...': 'Opening...',
  'Documento no disponible o no permitido.': 'Document unavailable or not permitted.',
  'Documento abierto en la aplicación predeterminada.': 'Document opened in the default application.',
  'Disponible en la aplicación de escritorio.': 'Available in the desktop application.',
  'El envío requiere tu revisión y aprobación.': 'Sending requires your review and approval.',
  'Solo se admiten PDF y DOCX disponibles.': 'Only available PDF and DOCX files are supported.',
  "Proveedor de WhatsApp incompatible": "WhatsApp provider mismatch",
  "Verifica la configuración del servidor y de la aplicación.": "Check the server and application configuration.",
  "Mensaje aceptado por Meta; entrega no confirmada.": "Message accepted by Meta; delivery not confirmed.",
  "Meta aceptó el mensaje, pero el registro está incompleto.": "Meta accepted the message, but bookkeeping is incomplete.",
  "Se requiere una plantilla aprobada por Meta.": "An approved Meta template is required.",
  "El cliente solicitó no recibir mensajes.": "The customer opted out of receiving messages.",
  "No se pudo confirmar el envío. Revisa el estado antes de reintentar.": "Sending could not be confirmed. Check the status before retrying.",
  "Conectando al servidor": "Connecting to server",
  "Esperando conexión con el backend.": "Waiting for backend connection.",
  "Meta configurado": "Meta configured",
  "La aprobación de contacto proactivo ya no es válida.": "The outreach approval is no longer valid.",
  "No se pudo verificar la aprobación de contacto proactivo.": "Could not verify outreach approval.",
  "Revisa los candidatos y aprueba o rechaza. El mensaje lo escribes y lo envías tú desde el chat; nada se genera ni se envía automáticamente.": "Review candidates and approve or reject them. Write and send the message yourself from the chat; nothing is generated or sent automatically.",
  "Saldrá de la lista de outreach y no se le enviará ningún mensaje. No es una baja: puedes restaurarlo desde \"No elegibles\".": "The customer will be removed from the outreach list. No message will be sent. This is not an opt-out; you can restore the customer from Ineligible.",
  "Sería el intento": "This would be attempt",
  "Abre el chat y escribe el mensaje": "Open the chat and compose the message",
  "intento": "attempt",
  "El próximo mensaje que envíes contará como intento": "The next message you send will count as attempt",
  "¿Rechazar a": "Reject",
  "Escribió hace": "Last contacted us",
  "días; se requieren al menos 90 días sin actividad.": "days ago; at least 90 days of inactivity are required.",
  "Sin actividad hace": "Inactive for",
  "días; el límite es 1095 días.": "days; the limit is 1095 days.",
  // Outreach review
  "Contacto proactivo": "Outreach",
  "Outreach proactivo": "Proactive outreach",
  "Por revisar": "Pending review",
  "Aprobados": "Approved",
  "Contactados": "Contacted",
  "No elegibles": "Ineligible",
  "Elegible": "Eligible",
  "Aprobado": "Approved",
  "Rechazado": "Rejected",
  "No elegible": "Ineligible",
  "Aprobar": "Approve",
  "Rechazar": "Reject",
  "Restaurar": "Restore",
  "Abrir chat": "Open chat",
  "Volver al chat": "Back to chat",
  "Actualizar": "Refresh",
  "Actualizando...": "Refreshing...",
  "Consentimiento": "Consent",
  "Inactividad": "Inactivity",
  "Intentos y frecuencia": "Attempts and frequency",
  "Categoría": "Category",
  "Inactivo": "Inactive",
  "días": "days",
  "Intentos": "Attempts",
  "de": "of",
  "Último envío": "Last outreach",
  "Nota": "Note",
  "Respondió": "Responded",
  "Límite de intentos alcanzado": "Attempt limit reached",
  "Esperando respuesta": "Awaiting response",
  "Contactado": "Contacted",
  "Ocultar razones": "Hide reasons",
  "Ver todas las razones": "View all reasons",
  "Motivo (opcional)": "Reason (optional)",
  "Ej.: el cliente pidió que lo contactáramos más adelante": "Example: the customer requested to be contacted later",
  "Cumple las 5 reglas de outreach.": "Meets all 5 outreach rules.",
  "No hay candidatos nuevos por revisar.": "No new candidates awaiting review.",
  "No hay clientes aprobados esperando un mensaje.": "No approved customers awaiting a message.",
  "Todavía no se ha enviado outreach a ningún cliente.": "No outreach messages have been sent yet.",
  "No hay clientes excluidos.": "No excluded customers.",
  "Cliente aprobado para outreach": "Customer approved for outreach",
  "Escríbelo tú; no se genera automáticamente.": "Compose the message manually; it is not generated automatically.",
  "No se pudieron cargar los candidatos de outreach.": "Could not load outreach candidates.",
  "Este cliente todavía no tiene un chat disponible.": "This customer does not have an available chat yet.",
  "Mensaje enviado, pero no se pudo registrar el intento de outreach.": "Message sent, but the outreach attempt could not be recorded.",
  "Mensaje de outreach enviado y registrado.": "Outreach message sent and recorded.",
  "Mensaje enviado como parte del mismo intento de outreach.": "Message sent as part of the same outreach attempt.",
  "Ya se envió el mensaje de outreach. Espera la respuesta del cliente o una nueva aprobación.": "The outreach message was already sent. Wait for the customer to reply or for a new approval.",
  "El intento de outreach anterior no se pudo registrar. Inténtalo de nuevo antes de enviar otro mensaje.": "The previous outreach attempt could not be recorded. Try again before sending another message.",
  "El cliente pidió no ser contactado; no se le pueden enviar mensajes.": "The customer asked not to be contacted; messages can't be sent to them.",
  "Archivo enviado, pero no se pudo registrar el intento de outreach.": "File sent, but the outreach attempt could not be recorded.",
  "El cliente ya no cumple las reglas de outreach.": "The customer no longer meets the outreach rules.",
  "El cliente no tiene una aprobación vigente.": "The customer does not have a valid approval.",
  "El cliente no estaba rechazado.": "The customer was not rejected.",
  "No se encontró el perfil del cliente.": "Customer profile not found.",
  "El cliente pidió no ser contactado.": "The customer requested not to be contacted.",
  "El cliente se dio de baja del outreach.": "The customer opted out of outreach.",
  "Perfil marcado para revisión manual.": "Profile flagged for manual review.",
  "Perfil marcado para eliminación.": "Profile flagged for deletion.",
  "Rechazado por un operador (no es una baja del cliente).": "Rejected by an operator (not a customer opt-out).",
  "No hay mensajes del cliente registrados.": "No customer messages have been recorded.",
  "Ya tiene un mensaje pendiente de aprobación.": "A message is already awaiting approval.",
  "El cliente respondió al outreach.": "The customer responded to outreach.",
  "Ya se enviaron los 3 intentos permitidos.": "All 3 permitted attempts have been sent.",
  "Se envió outreach hace menos de 7 días.": "Outreach was sent less than 7 days ago.",
  "No tiene categoría Training o Research.": "No Training or Research category.",
  "Categoría Other: requiere atención manual.": "Other category: requires manual attention.",
  "No hay un tema de interés concreto.": "No specific topic of interest.",
  "Servidor": "Backend",
  "Puente": "Bridge",
  // General
  "Idioma": "Language",
  "Todos": "All",
  "Pendientes": "Pending",
  "Enviados": "Sent",
  "Guardar": "Save",
  "Cancelar": "Cancel",
  "Limpiar": "Clear",
  "Eliminar": "Delete",
  "Buscar": "Search",
  "Nombre": "Name",
  "Grupo": "Group",
  "Sin contacto": "No contact",
  "Más opciones": "More options",

  // WhatsApp login
  "WhatsApp Asistente de IA": "WhatsApp AI Assistant",
  "Escanea el código QR": "Scan the QR code",
  "Usa tu teléfono para escanear este código QR y conectar tu cuenta de WhatsApp":
    "Use your phone to scan this QR code and connect your WhatsApp account",
  "El código QR se actualiza cada 15 segundos":
    "The QR code refreshes every 15 seconds",
  "Cargando...": "Loading...",
  "Por favor espera mientras se conecta el servicio de WhatsApp":
    "Please wait while the WhatsApp service connects",
  "Error de conexión": "Connection error",
  "No se pudo conectar con el servicio de WhatsApp. Por favor intenta de nuevo.":
    "Could not connect to the WhatsApp service. Please try again.",
  "Cerrando...": "Logging out...",
  "Cerrar sesion": "Log out",
  "Se cerrará la sesión actual de WhatsApp. ¿Deseas continuar?":
    "The current WhatsApp session will be closed. Do you want to continue?",

  // Conversations and contacts
  "Buscar nombre, número, grupo o mensaje...":
    "Search name, number, group or message...",
  "+ Contacto": "+ Contact",
  "Buscando WhatsApp...": "Searching WhatsApp...",
  "Número con país, ej. 51999999999":
    "Number with country code, e.g. 51999999999",
  "Resultados WhatsApp": "WhatsApp results",
  "Contacto local": "Local contact",
  "Contacto de WhatsApp": "WhatsApp contact",
  "Selecciona una conversación": "Select a conversation",
  "Sin conversación seleccionada": "No conversation selected",
  "mensajes": "messages",
  "Imagen de WhatsApp": "WhatsApp image",
  "Archivo adjunto": "Attachment",
  "Eliminar mensaje enviado": "Delete sent message",

  // AI assistant
  "Asistente de IA": "AI Assistant",
  "Spark AI": "Spark AI",
  "Proveedor IA": "AI provider",
  "Spark activa": "Spark active",
  "Spark no disponible": "Spark unavailable",
  "Backend desconectado": "Backend disconnected",
  "Spark AI no disponible": "Spark AI unavailable",
  "Spark AI activa": "Spark AI active",
  "Genera, edita y envía respuestas con revisión humana.":
    "Generate, edit and send responses with human review.",
  "Cobertura": "Coverage",
  "Aprobadas": "Approved",
  "Mensajes pendientes": "Pending messages",
  "No hay mensajes pendientes en esta conversación.":
    "There are no pending messages in this conversation.",
  "Generando...": "Generating...",
  "Generar respuesta": "Generate response",
  "Respuesta sugerida / editable": "Suggested / editable response",
  "Genera una respuesta o escribe una manualmente...":
    "Generate a response or write one manually...",
  "Sugerencia IA aplicada al borrador.":
    "AI suggestion applied to draft.",

  // Learning
  "Aprendizaje": "Learning",
  "Al enviar, se guarda localmente y Spark aprende solo si la respuesta pasa el filtro de calidad.":
    "When sent, the response is saved locally. Spark learns only if it passes the quality filter.",
  "Ocultar avanzado": "Hide advanced",
  "Avanzado": "Advanced",
  "Tema": "Topic",
  "Tipo": "Type",
  "Selecciona un tema": "Select a topic",
  "Selecciona un tipo": "Select a type",
  "Curso": "Course",
  "Soporte": "Support",
  "Saludo": "Greeting",
  "Reclamo": "Complaint",
  "Información": "Information",
  "Info": "Info",
  "Otro": "Other",
  "Palabras clave": "Keywords",
  "general, pago, curso...": "general, payment, course...",
  "Peso de aprendizaje": "Learning weight",

  // Sending and notifications
  "Adjuntar": "Attach",
  "Enviando...": "Sending...",
  "Enviar": "Send",
  "No se pudo generar respuesta. Revisa Spark AI.":
    "Could not generate a response. Check Spark AI.",
  "Mensaje enviado. No se pudo confirmar todo el registro remoto.":
    "Message sent. Full remote logging could not be confirmed.",
  "Mensaje enviado.": "Message sent.",
  "No se pudo enviar. Intenta de nuevo.":
    "Could not send. Please try again.",
  "Escribe nombre y número.": "Enter a name and number.",
  "Contacto guardado.": "Contact saved.",
  "No se pudo guardar contacto": "Could not save contact",
  "Archivo enviado.": "File sent.",
  "No se pudo enviar archivo": "Could not send file",
  "No se pudo leer el archivo": "Could not read the file",
  "Solo se pueden eliminar mensajes enviados con el nuevo bridge Baileys.":
    "Only messages sent using the new Baileys bridge can be deleted.",
  "Intentar eliminar este mensaje enviado? WhatsApp puede rechazarlo si ya es muy antiguo.":
    "Attempt to delete this sent message? WhatsApp may reject it if it is too old.",
  "Solicitud de eliminación enviada a WhatsApp.":
    "Deletion request sent to WhatsApp.",
  "No se pudo eliminar": "Could not delete",
  "Entrenamiento local guardado.": "Local training saved.",
  "Enviado y aprendido en Spark.": "Sent and learned in Spark.",
  "Enviado. No se entrenó en Spark": "Sent. Spark training skipped",
  "Enviado. Feedback local guardado, pero Spark no confirmó aprendizaje.":
    "Sent. Local feedback saved, but Spark did not confirm learning."
};

const es = {
  "Training": "Capacitación",
  "Research": "Investigación",
  "Other": "Otro",
  "Unknown": "Desconocido",
  "patient safety": "Seguridad del paciente",
  "leadership": "Liderazgo",
};

export function translate(language, text) {
  if (language === 'pt') return Object.prototype.hasOwnProperty.call(pt, text) ? pt[text] : text;
  if (language !== 'en') {
    return Object.prototype.hasOwnProperty.call(es, text)
      ? es[text]
      : text;
  }
  return Object.prototype.hasOwnProperty.call(en, text)
    ? en[text]
    : text;
}

export function getSavedLanguage() {
  try {
    const saved = localStorage.getItem('hmaLanguage');
    return ['en', 'es', 'pt'].includes(saved) ? saved : 'es';
  } catch {
    return 'es';
  }
}

export function saveLanguage(language) {
  try {
    localStorage.setItem('hmaLanguage', language);
  } catch {
    // Language switching remains available without persistent storage.
  }
}

export function translateNotice(language, text) {
  if (!text || language === 'es') return text;

  const prefixes = [
    'No se pudo guardar contacto',
    'No se pudo enviar archivo',
    'No se pudo eliminar',
    'Enviado. No se entrenó en Spark'
  ];

  for (const prefix of prefixes) {
    if (text.startsWith(prefix + ':')) {
      return translate(language, prefix) + text.slice(prefix.length);
    }
  }

  return translate(language, text);
}
