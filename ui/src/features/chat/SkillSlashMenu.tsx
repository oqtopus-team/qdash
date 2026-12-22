import type { ChatSkill } from "@/lib/chatSkills";

/** The id of a skill option, for the message field's `aria-activedescendant`. */
export function skillOptionId(listId: string, index: number): string {
  return `${listId}-option-${index}`;
}

/**
 * The skills matching a `/command` being typed, above the message field. The field keeps
 * focus and drives the list as a combobox; the mouse can pick an option too.
 */
export function SkillSlashMenu({
  id,
  skills,
  activeIndex,
  onActivate,
  onPick,
}: {
  id: string;
  skills: readonly ChatSkill[];
  activeIndex: number;
  onActivate: (index: number) => void;
  onPick: (skill: ChatSkill) => void;
}) {
  return (
    <ul
      id={id}
      role="listbox"
      aria-label="Skills"
      className="menu menu-sm absolute bottom-full left-0 right-0 z-50 mb-2 max-h-64 flex-nowrap overflow-y-auto rounded-box border border-base-300 bg-base-100 shadow-lg"
    >
      {skills.map((skill, i) => (
        <li
          key={skill.name}
          id={skillOptionId(id, i)}
          role="option"
          aria-selected={i === activeIndex}
        >
          <div
            className={`flex flex-col items-start gap-0.5 ${i === activeIndex ? "menu-focus" : ""}`}
            onMouseDown={(e) => {
              // Keep focus in the message field.
              e.preventDefault();
              onPick(skill);
            }}
            onMouseMove={() => {
              if (i !== activeIndex) onActivate(i);
            }}
          >
            <span className="font-mono text-xs">/skill:{skill.name}</span>
            {skill.description && (
              <span className="line-clamp-2 text-xs text-base-content/60">{skill.description}</span>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}
