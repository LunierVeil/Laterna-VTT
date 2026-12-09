import { equipmentBlock } from "./equipment.ts";
import type { SheetSchema } from "../../../entities/character/model/legacy-sheet-schema";

/**
 * Моб или NPC - шаблон. Хиты здесь - максимум: текущие у каждого экземпляра
 * на карте свои (хранятся на токене), иначе пять гоблинов с одного листа
 * падали бы от одного удара. Другой вариант моба - копия листа.
 *
 * Как и в листе персонажа - только поля, правила не проверяются.
 */
export const mob: SheetSchema = {
  id: "mob",
  title: "Моб / NPC",
  portrait: "portrait",
  summary: {
    subtitle: ["size", "kind"],
    stats: [
      { key: "hp.max", label: "Хиты", kind: "number" },
      { key: "ac", label: "КД", kind: "number" },
      { key: "speed", label: "Скорость", kind: "text" },
      { key: "initiative", label: "Инициатива", kind: "number" },
      { key: "cr", label: "Опасность", kind: "text" },
    ],
  },
  token: {
    // current - тоже максимум: у экземпляра на карте текущие хиты свои (Token.hp).
    bar: { current: "hp.max", max: "hp.max" },
    badge: { key: "ac", label: "КД" },
    speed: "speed",
    initiative: "initiative",
  },
  tabs: [
    {
      id: "main",
      title: "Главное",
      blocks: [
        {
          kind: "fields",
          title: "Основное",
          fields: [
            { key: "kind", label: "Тип", kind: "text", width: 14 },
            { key: "size", label: "Размер", kind: "text", width: 10 },
            // Текстом: "1/4", "1/2" - не число.
            { key: "cr", label: "Опасность (CR)", kind: "text", width: 5 },
            { key: "hp.max", label: "Хиты", kind: "number", width: 5, min: 1, max: 99999 },
            { key: "ac", label: "КД", kind: "number", width: 4, min: 0, max: 40 },
            { key: "speed", label: "Скорость", kind: "text", width: 8 },
            // Ручное: у монстра бывает не равна модификатору Ловкости.
            { key: "initiative", label: "Инициатива", kind: "number", width: 4, min: -10, max: 30 },
          ],
        },
        {
          kind: "abilities",
          title: "Характеристики",
          path: "abilities",
          min: 1,
          max: 30,
          items: [
            { key: "str", label: "Сила" },
            { key: "dex", label: "Ловкость" },
            { key: "con", label: "Телосложение" },
            { key: "int", label: "Интеллект" },
            { key: "wis", label: "Мудрость" },
            { key: "cha", label: "Харизма" },
          ],
        },
        {
          kind: "fields",
          title: "Чувства и защита",
          fields: [
            { key: "senses", label: "Чувства", kind: "text", width: 24 },
            { key: "languages", label: "Языки", kind: "text", width: 24 },
            { key: "defenses", label: "Сопротивления и иммунитеты", kind: "text", width: 30 },
            // Текстом, как в статблоке: "Лов +4, Скрытность +6".
            { key: "saves_skills", label: "Спасброски и навыки", kind: "text", width: 30 },
          ],
        },
        {
          kind: "table",
          title: "Атаки",
          path: "attacks",
          addLabel: "Добавить атаку",
          columns: [
            { key: "name", label: "Название", kind: "text" },
            { key: "attack", label: "Атака", kind: "text", width: 5 },
            { key: "damage", label: "Урон", kind: "text", width: 8 },
            { key: "type", label: "Тип", kind: "text", width: 8 },
          ],
          rolls: {
            titleKey: "name",
            items: [
              {
                label: "атака",
                key: "attack",
                d20: { normal: "1d20", advantage: "2d20kh1", disadvantage: "2d20kl1" },
              },
              { label: "урон", key: "damage" },
            ],
          },
        },
        {
          kind: "cards",
          title: "Особенности",
          path: "traits",
          titleKey: "title",
          addLabel: "+ Особенность",
          resourcesPath: "resources",
          fields: [],
        },
        {
          kind: "cards",
          title: "Реакции",
          path: "reactions",
          titleKey: "title",
          addLabel: "+ Реакция",
          resourcesPath: "resources",
          fields: [],
        },
        {
          kind: "fields",
          title: "Заметки",
          // Старые мобы писали особенности сюда - поле осталось, данные целы.
          fields: [{ key: "notes", label: "Заметки", kind: "longtext" }],
        },
      ],
    },
    {id: "gear", title: "Снаряжение", blocks: [{...equipmentBlock, weight: undefined}]},
  ],
};

const ACTION_CARD_FIELDS = [
  {
    key: "action_kind",
    label: "Вид",
    kind: "select" as const,
    options: [
      { value: "", label: "—" },
      { value: "melee", label: "Рукопашная атака" },
      { value: "ranged", label: "Дальнобойная атака" },
      { value: "melee_ranged", label: "Рукоп. / дальноб." },
      { value: "spell", label: "Атака заклинанием" },
      { value: "multiattack", label: "Мультиатака" },
      { value: "special", label: "Особое" },
    ],
  },
  { key: "hit_bonus", label: "Попадание (+N)", kind: "number" as const, width: 4, min: -20, max: 30 },
  { key: "reach", label: "Дистанция", kind: "text" as const, width: 10 },
  { key: "damage", label: "Урон (формула)", kind: "text" as const, width: 14 },
  { key: "damage_type", label: "Тип урона", kind: "text" as const, width: 12 },
  {
    key: "save_ability",
    label: "Спасбросок",
    kind: "select" as const,
    options: [
      { value: "", label: "—" },
      { value: "str", label: "Сил" },
      { value: "dex", label: "Лов" },
      { value: "con", label: "Тел" },
      { value: "int", label: "Инт" },
      { value: "wis", label: "Мдр" },
      { value: "cha", label: "Хар" },
    ],
  },
  { key: "save_dc", label: "СЛ", kind: "number" as const, width: 3, min: 1, max: 40 },
  { key: "recharge", label: "Перезарядка", kind: "text" as const, width: 8 },
  { key: "usage_limit", label: "Лимит", kind: "text" as const, width: 10 },
  { key: "resource_id", label: "Ресурс", kind: "select" as const, options: [] },
];

/** Unified PB-21B2 creature editor schema for all monsters, NPCs, companions and SRD copies. */
export const srdMob: SheetSchema = {
  ...mob,
  tabs: [
    {
      ...mob.tabs[0],
      blocks: [
        {
          kind: "fields",
          title: "Основное",
          fields: [
            {
              key: "role",
              label: "Роль",
              kind: "select",
              options: [
                { value: "", label: "Монстр" },
                { value: "npc", label: "NPC" },
                { value: "companion", label: "Спутник" },
              ],
            },
            { key: "kind", label: "Тип", kind: "text", width: 14 },
            { key: "size", label: "Размер", kind: "text", width: 10 },
            { key: "alignment", label: "Мировоззрение", kind: "text", width: 14 },
            { key: "cr", label: "Опасность (CR)", kind: "text", width: 5 },
            { key: "xp", label: "XP", kind: "number", width: 6, min: 0 },
            { key: "hp.max", label: "Хиты", kind: "number", width: 5, min: 1, max: 99999 },
            { key: "hit_dice", label: "Кости хитов", kind: "text", width: 10 },
            { key: "ac", label: "КД", kind: "number", width: 4, min: 0, max: 40 },
            { key: "ac_details", label: "Условия КД", kind: "text", width: 16 },
            { key: "speed", label: "Скорость", kind: "text", width: 18 },
            { key: "initiative", label: "Инициатива", kind: "number", width: 4, min: -10, max: 30 },
          ],
        },
        mob.tabs[0].blocks[1],
        mob.tabs[0].blocks[2],
        mob.tabs[0].blocks[3],
        {
          kind: "cards",
          title: "Особенности",
          path: "traits",
          titleKey: "title",
          addLabel: "+ Особенность",
          resourcesPath: "resources",
          fields: ACTION_CARD_FIELDS,
        },
        {
          kind: "cards",
          title: "Действия",
          path: "actions",
          titleKey: "title",
          addLabel: "+ Действие",
          resourcesPath: "resources",
          fields: ACTION_CARD_FIELDS,
        },
        {
          kind: "cards",
          title: "Бонусные действия",
          path: "bonusActions",
          titleKey: "title",
          addLabel: "+ Бонусное действие",
          resourcesPath: "resources",
          fields: ACTION_CARD_FIELDS,
        },
        {
          kind: "cards",
          title: "Реакции",
          path: "reactions",
          titleKey: "title",
          addLabel: "+ Реакция",
          resourcesPath: "resources",
          fields: ACTION_CARD_FIELDS,
        },
        {
          kind: "fields",
          title: "Легендарные действия — условия",
          fields: [{ key: "legendary_intro", label: "Условия", kind: "longtext" }],
        },
        {
          kind: "cards",
          title: "Легендарные действия",
          path: "legendaryActions",
          titleKey: "title",
          addLabel: "+ Легендарное действие",
          resourcesPath: "resources",
          fields: ACTION_CARD_FIELDS,
        },
        {
          kind: "fields",
          title: "Действия логова — условия",
          fields: [{ key: "lair_intro", label: "Условия", kind: "longtext" }],
        },
        {
          kind: "cards",
          title: "Действия логова",
          path: "lairActions",
          titleKey: "title",
          addLabel: "+ Действие логова",
          resourcesPath: "resources",
          fields: ACTION_CARD_FIELDS,
        },
        mob.tabs[0].blocks[6],
      ],
    },
    {
      id: "statblock",
      title: "Статблок",
      blocks: [
        {
          kind: "fields",
          title: "Защиты и уточнения",
          fields: [
            { key: "damage_vulnerabilities", label: "Уязвимости", kind: "longtext" },
            { key: "damage_resistances", label: "Сопротивления", kind: "longtext" },
            { key: "damage_immunities", label: "Иммунитеты к урону", kind: "longtext" },
            { key: "condition_immunities", label: "Иммунитеты к состояниям", kind: "longtext" },
            { key: "condition_notes", label: "Условия состояний", kind: "longtext" },
            { key: "source_note", label: "Примечание", kind: "longtext" },
          ],
        },
        {
          kind: "table",
          title: "Спасброски",
          path: "savingThrows",
          addLabel: "Добавить спасбросок",
          columns: [
            { key: "ability", label: "Характеристика", kind: "text" },
            { key: "bonus", label: "Бонус", kind: "number", width: 5 },
          ],
          rolls: {
            titleKey: "ability",
            items: [
              {
                label: "спасбросок",
                key: "bonus",
                d20: { normal: "1d20", advantage: "2d20kh1", disadvantage: "2d20kl1" },
              },
            ],
          },
        },
        {
          kind: "table",
          title: "Навыки",
          path: "skills",
          addLabel: "Добавить навык",
          columns: [
            { key: "name", label: "Название", kind: "text" },
            { key: "bonus", label: "Бонус", kind: "number", width: 5 },
          ],
          rolls: {
            titleKey: "name",
            items: [
              {
                label: "проверка",
                key: "bonus",
                d20: { normal: "1d20", advantage: "2d20kh1", disadvantage: "2d20kl1" },
              },
            ],
          },
        },
        {
          kind: "fields",
          title: "Сюжет и описание NPC",
          fields: [
            { key: "faction", label: "Фракция / организация", kind: "text", width: 20 },
            { key: "location", label: "Локация", kind: "text", width: 20 },
            { key: "appearance", label: "Внешность", kind: "longtext" },
            { key: "personality", label: "Черты характера", kind: "longtext" },
            { key: "ideals", label: "Идеалы", kind: "longtext" },
            { key: "bonds", label: "Привязанности", kind: "longtext" },
            { key: "flaws", label: "Слабости", kind: "longtext" },
            { key: "background", label: "Предыстория и мотивация", kind: "longtext" },
          ],
        },
      ],
    },
    { id: "spells", title: "Заклинания", blocks: [] },
    ...mob.tabs.slice(1),
  ],
};

export const creatureMob = srdMob;

/**
 * PB-21B2: единый редактор существ для всех шаблонов Character(system="mob")
 * (монстры, NPC, спутники, авторские и копии SRD).
 * Сохраняем экспорт `mob` для обратной совместимости legacy-тестов и контракта.
 */
export function selectMobSchema(_data?: Record<string, unknown> | null): SheetSchema {
  return srdMob;
}
