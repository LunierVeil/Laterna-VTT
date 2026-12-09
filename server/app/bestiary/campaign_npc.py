"""Materialize the existing NPC adapter into the canonical mob sheet.

Only mob fields are editable. srd_import is a retained source archive, never
an alternate editor model or a source for overwriting later sheet edits.
"""
from copy import deepcopy
from uuid import uuid4

from .catalog import load_catalog
from .npc_adapter import adapt_srd_npc


def mob_from_srd(template_id: str, sheet_id: str) -> tuple[str, dict]:
    catalog = load_catalog()
    snapshot = catalog.make_homebrew_draft(template_id, uuid4())
    source = snapshot.statblock
    cards = {
        section: [f'c-{uuid4()}' for _ in getattr(source, section)]
        for section in ('traits', 'actions', 'bonus_actions', 'reactions', 'legendary_actions')
        if getattr(source, section)
    }
    imported = adapt_srd_npc(snapshot, catalog.manifest, sheet_id=sheet_id, card_ids=cards)
    draft = imported['draft']
    stat = draft['statblock']
    data = {
        'kind': stat['creatureType'], 'size': stat['size'], 'alignment': stat['alignment'],
        'ac': stat['armorClass']['value'], 'hp': {'max': stat['hp']['max']},
        'hit_dice': stat['hp']['hitDice'], 'speed': stat['movement'],
        # Каноническое поле характеристик — только score; modifier вычисляется на лету
        # (оригинальный SRD {score, modifier} сохраняется в read-only srd_import.snapshot).
        'abilities': {key: {'score': val['score']} for key, val in stat['abilityScores'].items()},
        'senses': stat['senses'], 'languages': stat['languages'],
        'cr': stat['challengeRating'], 'xp': stat['xp'],
        'srd_import': {
            **imported['import_metadata'],
            'snapshot': snapshot.model_dump(mode='json'),
            'manifest': catalog.manifest.model_dump(mode='json'),
        },
    }
    if 'details' in stat['armorClass']:
        data['ac_details'] = stat['armorClass']['details']
    for key in ('savingThrows', 'skills'):
        data[key] = [{'id': f'i-{uuid4()}', **item} for item in stat[key]]
    for source_key, target in (
        ('damageResistances', 'damage_resistances'), ('damageVulnerabilities', 'damage_vulnerabilities'),
        ('damageImmunities', 'damage_immunities'), ('conditionImmunities', 'condition_immunities'),
        ('legendaryIntro', 'legendary_intro'), ('sourceNote', 'source_note'),
    ):
        if source_key in stat:
            data[target] = stat[source_key]
    for section, abilities in stat['sections'].items():
        data[section] = []
        for ability in abilities:
            card = deepcopy(ability)
            card['title'] = card.pop('label')
            # Text becomes the existing RichText document, including line breaks.
            card['doc'] = {'type': 'doc', 'content': [
                {'type': 'paragraph', **({'content': [{'type': 'text', 'text': line}]} if line else {})}
                for line in card.pop('text').split('\n')
            ]}
            data[section].append(card)
    return draft['name'], data
