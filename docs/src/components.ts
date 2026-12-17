/**
 * MDX globals registry — components available inside MDX without `import`.
 * Wired via `<Content components={components} />` in `[...slug].astro`.
 * Add new components here as you build (or install) them.
 */

import { Aside } from "./components/ui/aside";
import { Badge } from "./components/ui/badge";
import Diagram from "./components/Diagram.astro";
import Disclosure from "./components/Disclosure.astro";
import { Card } from "./components/ui/card";
import { CardGrid } from "./components/ui/card-grid";
import { FileTree } from "./components/ui/file-tree";
import { LinkButton } from "./components/ui/link-button";
import { PackageManagers } from "./components/ui/package-managers";
import { Step, Steps } from "./components/ui/steps";
import { Tabs, TabItem } from "./components/ui/tabs";

export const components = {
  Aside,
  Badge,
  Card,
  CardGrid,
  // A titled section that starts closed; composes the headless ui/collapsible.
  Collapsible: Disclosure,
  Diagram,
  FileTree,
  LinkButton,
  PackageManagers,
  Step,
  Steps,
  TabItem,
  Tabs,
};
