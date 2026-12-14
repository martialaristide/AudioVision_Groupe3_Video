"""Télécharge une fois le modèle Whisper (internet nécessaire), pour une utilisation ensuite hors ligne.

    python scripts/telecharger_modele_whisper.py            # « small » : meilleur compromis pour le français (~480 Mo)
    python scripts/telecharger_modele_whisper.py base       # plus léger (~145 Mo), moins précis
    python scripts/telecharger_modele_whisper.py tiny       # pour les tests (~75 Mo)

Le modèle est rangé dans third_party/whisper/<taille>, à côté de l'application,
puis chargé sans internet (local_files_only=True).
"""

from __future__ import annotations

import sys
from pathlib import Path

TAILLES = {"tiny": "~75 Mo", "base": "~145 Mo", "small": "~480 Mo", "medium": "~1,5 Go"}


def main() -> int:
    taille = sys.argv[1] if len(sys.argv) > 1 else "small"
    if taille not in TAILLES:
        print(f"Taille inconnue : {taille}. Choix : {', '.join(TAILLES)}")
        return 2
    try:
        from faster_whisper import download_model
    except ImportError:
        print("faster-whisper n'est pas installé : pip install -r requirements-whisper.txt")
        return 1
    dest = Path(__file__).resolve().parents[1] / "third_party" / "whisper" / taille
    if (dest / "model.bin").is_file():
        print(f"Modèle déjà présent : {dest}")
        return 0
    dest.mkdir(parents=True, exist_ok=True)
    print(f"Téléchargement du modèle Whisper « {taille} » ({TAILLES[taille]}) vers {dest} ...")
    try:
        download_model(taille, output_dir=str(dest))
    except Exception as exc:
        print(f"Échec du téléchargement : {exc}\nVérifiez la connexion internet et relancez la commande.")
        return 1
    print("Modèle prêt. La transcription fonctionne maintenant sans internet.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
