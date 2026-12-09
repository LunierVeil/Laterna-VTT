/**
 * Что показать на токене из привязанного листа. Приходит из React (листы
 * живут там) по id персонажа; у кого листа нет - у того и полоски нет.
 */
export interface CharacterStats {
  hp?: number;
  max?: number;
  tempHp?: number;
  badge?: string;
  /** Скорость в футах - подпись при перетаскивании: "25 / 30 фт". */
  speed?: number;
}
