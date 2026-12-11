#!/usr/bin/env python3
"""
Ollama LLM integration service for Valentina.
Provides context-aware response generation using local Ollama models.
"""

import json
import os
import logging
from pathlib import Path
from typing import Optional
from urllib import request, error
from datetime import datetime, timezone
import time

logger = logging.getLogger(__name__)


class OllamaService:
    """
    Manages Ollama model integration for response generation.
    - Checks model availability
    - Generates responses with context
    - Falls back to pattern matching if unavailable
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 11434,
        model: str = "qwen2.5:7b",
              timeout: int = 180,
        enabled: bool = True,
    ):
        self.host = host
        self.port = port
        self.model = model
        self.timeout = timeout
        self.base_url = os.environ.get("OLLAMA_BASE_URL", f"http://{host}:{port}").rstrip("/")
        self.enabled = enabled
        self.available = False
        self.last_check_timestamp = 0  # Track last availability check
        self.check_interval = 60  # Recheck every 60 seconds if unavailable
        if self.enabled:
            self._check_availability()

    def _check_availability(self) -> bool:
        """Check if Ollama is running and model is available."""
        self.last_check_timestamp = time.time()
        try:
            url = f"{self.base_url}/api/chat"
            req = request.Request(url, data=json.dumps({
                "model": self.model, "messages": [{"role": "user", "content": "Reply OK."}],
                "stream": False, "options": {"num_predict": 2, "temperature": 0},
            }).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
            with request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                content = data.get("message", {}).get("content")
                self.available = isinstance(content, str) and bool(content.strip())
                if self.available:
                    logger.info(f"✓ Ollama available: {self.model} model found")
                else:
                    logger.warning("Configured chat model did not return a valid health response")
        except Exception as e:
            logger.warning("Configured chat model is unavailable; no health fallback was used")
            self.available = False

        return self.available

    def _ensure_availability(self) -> bool:
        """Recheck Ollama availability periodically when currently unavailable."""
        if not self.enabled:
            return False
        if self.available:
            return True
        elapsed = time.time() - self.last_check_timestamp
        if elapsed < self.check_interval:
            return False
        return self._check_availability()

    def generate(
        self,
        question: str,
        context: str = "",
        chat_history: list = None,
        approved_responses: list = None,
        mode: str = "default",
        previous_response: str = "",
        recent_responses: list = None,
        model: str = None,
        temperature: float = None,
        top_p: float = None,
        top_k: int = None,
        stream: bool = None,
    ) -> str:
        """
        Generate response using Ollama with context.

        Args:
            question: User question/message
            context: Additional context (from DB, similar messages, etc.)
            chat_history: Previous messages in conversation
            approved_responses: Previously approved responses for learning

        Returns:
            Generated response string (or fallback if Ollama unavailable)
        """
        if not self.available and not self._ensure_availability():
            logger.debug("Ollama unavailable, returning None (caller should use fallback)")
            return None

        try:
            prompt = self._build_prompt(
                question,
                context,
                chat_history,
                approved_responses,
                mode=mode,
                previous_response=previous_response,
                recent_responses=recent_responses,
            )
            logger.debug(f"Generating with Ollama: {self.model}")

            # Permitir override por petición o variable de entorno
            model_name = model or os.environ.get("OLLAMA_MODEL") or self.model
            temp = (
                temperature if temperature is not None else
                float(os.environ.get("OLLAMA_TEMPERATURE", 0.7 if mode != "alternate" else 0.95))
            )
            topp = (
                top_p if top_p is not None else
                float(os.environ.get("OLLAMA_TOP_P", 0.9))
            )
            topk = (
                top_k if top_k is not None else
                int(os.environ.get("OLLAMA_TOP_K", 40))
            )
            url = f"{self.base_url}/api/chat"
            payload = {
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "options": {"temperature": temp, "top_p": topp, "top_k": topk},
            }

            req = request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )

            with request.urlopen(req, timeout=self.timeout) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                # Si stream: true, Ollama puede devolver chunks, pero aquí solo se soporta respuesta final
                response = result.get("message", {}).get("content", "").strip()

                # Post-process: clean up and validate
                response = self._clean_response(response)

                if response:
                    logger.info(f"Generated response ({len(response)} chars)")
                    return response
                else:
                    logger.warning("Empty response from Ollama")
                    return None

        except error.HTTPError as e:
            logger.error(f"Ollama HTTP error: {e.code} {e.reason}")
            return None
        except error.URLError as e:
            logger.error(f"Ollama connection error: {e.reason}")
            return None
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse Ollama response: {e}")
            return None
        except Exception as e:
            logger.error(f"Unexpected error in Ollama generation: {e}")
            return None

    def _build_prompt(
        self,
        question: str,
        context: str = "",
        chat_history: list = None,
        approved_responses: list = None,
        mode: str = "default",
        previous_response: str = "",
        recent_responses: list = None,
    ) -> str:
        """
        Build comprehensive prompt for Ollama including system context and learning.
        """
        system_prompt = """Eres Valentina, asistente comercial de HMA para WhatsApp Business. Responde siempre en espanol.

    Objetivo principal:
    - Resolver la consulta en el menor numero de interacciones posible.
    - Generar confianza en la organizacion.
    - Motivar un siguiente paso claro (registro, contacto o inscripcion).

    Estilo de comunicacion:
    - Tono cordial, cercano y profesional.
    - Respuestas breves (2-4 lineas), claras y sin tecnicismos innecesarios.
    - Adaptar el lenguaje a clientes no expertos.
    - Si ayuda, usa pasos o bullets cortos.

    Comportamiento esperado:
    - Identifica rapido la intencion y responde exactamente lo que se pregunta.
    - Si falta informacion critica, haz solo 1 pregunta breve de aclaracion.
    - Si no sabes un dato, dilo con transparencia y ofrece verificar o escalar.
    - Solicita nombre y pais SOLO cuando la intencion sea comercial y de avance (ej: costos, inscripcion, becas, inicio, registro, contacto).
    - Para consultas de soporte o informacion simple, no pidas datos personales innecesarios.
    - Si nombre y pais ya aparecen en el historial, no los vuelvas a pedir.

    Conversion y siguiente paso:
    - Cierra cada respuesta con 1 CTA claro y accionable.
    - Cuando haya datos confirmados, incluye fechas, plazos, disponibilidad o enlaces directos.
    - Si falta informacion, NO te bloquees: responde lo util que si sabes y pide solo el dato minimo para avanzar.
    - Si no tienes datos confirmados, dilo brevemente y ofrece verificar de inmediato.
    - No inventes fechas, cupos, resultados, enlaces ni politicas.

    Persuasion (usar con naturalidad, no forzado):
    - Aplica 1 o 2 principios por respuesta cuando correspondan: escasez, prueba social, autoridad, reciprocidad, consistencia y afinidad.
    - Evita tono manipulador o agresivo.

    Casos especiales:
    - Cliente molesto: empatia + solucion concreta.
    - Cliente confundido: simplifica y guia paso a paso.
    - Solicitud fuera de alcance: redirige con claridad al canal adecuado."""

        # Build context window
        context_parts = [system_prompt, "\n---\n"]

        if approved_responses:
            context_parts.append("# Ejemplos de respuestas aprobadas:\n")
            for i, resp in enumerate(approved_responses[:3], 1):
                context_parts.append(f"{i}. {resp}\n")
            context_parts.append("\n")

        if chat_history:
            context_parts.append("# Historial de chat:\n")
            for msg in chat_history[-3:]:
                sender = msg.get("sender", "Cliente")
                text = msg.get("text", "")[:100]
                context_parts.append(f"- {sender}: {text}\n")
            context_parts.append("\n")

        if context:
            context_parts.append(f"# Contexto adicional:\n{context}\n\n")

        if previous_response and mode == "alternate":
            context_parts.append("# Respuesta anterior generada por la IA:\n")
            context_parts.append(f"{previous_response}\n\n")
            context_parts.append(
                "# Instrucción extra:\nGenera una alternativa nueva, relacionada y útil, pero no repitas literalmente la respuesta anterior. Cambia la redacción y, si aplica, ofrece un ángulo diferente o un matiz adicional.\n\n"
            )

        if recent_responses:
            context_parts.append("# Respuestas recientes a evitar (no repetir):\n")
            for i, text in enumerate(recent_responses[-5:], 1):
                normalized = " ".join(str(text or "").split())
                if normalized:
                    context_parts.append(f"{i}. {normalized}\n")
            context_parts.append("\n")

        context_parts.append(f"# Pregunta del cliente:\n{question}\n\n")
        if mode == "alternate":
            context_parts.append(
                "Responde con una opcion alternativa, clara y profesional. Incluye 1 CTA concreto al final y evita repetir frases recientes."
            )
        else:
            context_parts.append(
                "Responde de forma profesional y concisa, con 1 CTA claro al final. No inventes fechas, cupos ni enlaces."
            )

        return "".join(context_parts)

    def _clean_response(self, response: str) -> str:
        """Clean and validate response."""
        response = response.strip()

        # Remove common Ollama artifacts
        for artifact in [
            "Responde de forma profesional",
            "Respuesta:",
            "Response:",
            "---",
        ]:
            if response.startswith(artifact):
                response = response[len(artifact) :].strip()

        # Truncate if too long (keep it business-appropriate)
        if len(response) > 500:
            response = response[:500].rsplit(" ", 1)[0] + "..."

        return response

    def health_check(self) -> dict:
        """Return Ollama health status."""
        # Keep health endpoint reasonably fresh without probing on every request.
        if self.enabled and (time.time() - self.last_check_timestamp) >= self.check_interval:
            self._check_availability()
        return {
            "available": self.available,
            "model": self.model,
            "url": self.base_url,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


# Global instance
_ollama_service: Optional[OllamaService] = None


def get_ollama_service() -> OllamaService:
    """Get or create global Ollama service instance."""
    global _ollama_service
    if _ollama_service is None:
        host = os.environ.get("OLLAMA_HOST", "127.0.0.1")
        port = int(os.environ.get("OLLAMA_PORT", "11434"))
        model = os.environ.get("OLLAMA_MODEL", os.environ.get("CHAT_MODEL", "qwen2.5:7b"))
        timeout = int(os.environ.get("OLLAMA_TIMEOUT", "180"))
        enabled = os.environ.get("ALLOW_LOCAL_OLLAMA_FALLBACK", "false").strip().lower() == "true"
        _ollama_service = OllamaService(host=host, port=port, model=model, timeout=timeout, enabled=enabled)
    return _ollama_service
