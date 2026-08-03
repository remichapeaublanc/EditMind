"""consolidation — module de consolidation des transcriptions tri-source.

Portage Jalon 2 depuis EditMind_v0 (app/modules/consolidation/). Pipeline
canonique porté : Gemma via l'API Google (palier gratuit) — les chemins
Haiku/SDK Anthropic (llm_client.py, llm_client_sdk.py) et l'orchestrateur
consolidator.py ne sont PAS portés (décision projet : un seul client LLM,
un seul script batch, cf. scripts/transcription/consolidate_batch_gemma.py).

Pipeline : ancrage Pyannote (fallback GLADIA si le fichier n'a pas de
Pyannote — jamais Whisper seul comme ancre, il hallucine sur le silence)
        → récupération de la paire (Gladia, Whisper) alignée par overlap TC
        → appel LLM Gemma avec prompt riche
        → insertion dans transcription.consolidated_segment.

(L'ancienne version de cette docstring affirmait un fallback Whisper — faux,
cf. audit_archive/2_AUDIT.md : le fallback réel est Gladia,
Whisper est explicitement exclu comme ancre dans aligner.py.)

Sous-modules :
  - aligner        : récupère les paires alignées par overlap TC (ancrage
    Pyannote/Gladia), construit les "unités de consolidation".
  - prompt_builder  : construit le system prompt (personnes connues + dico
    métier + pièges d'hallucination + barème narrative_rating 0-5).
  - llm_client_gemini : wrapper Google Gemini/Gemma (API Google AI Studio,
    palier gratuit), avec gestion des quotas et parsing JSON tolérant.

Note (2026-08) : la consolidation des ~61 000 segments est déjà faite en
base. Ces modules + scripts/transcription/consolidate_batch_gemma.py
servent à la maintenance/reprise (fichiers ratés, quota interrompu), pas à
un nouveau batch massif — voir scripts/transcription/README.md.
"""
