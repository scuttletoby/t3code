/**
 * Fork (assistant): the face over the home list, at its bottom right above the tab bar and the New
 * thread button, which has the corner itself. The list ends above it, so it covers no row's text for
 * good. Beside an open thread (a tablet) that thread's header has the face instead.
 */
import { use, type ReactNode } from "react";
import { Platform, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { FabTopContext } from "../../features/home/FabScrollContext";
import { useSelectWorkspaceDetail } from "../../features/layout/workspace/useSelectWorkspaceDetail";
import { useWorkspaceTabControls } from "../../features/layout/workspace/WorkspaceTabsContext";
import { useAndroidFloatingTabs } from "../../features/settings/appearance/AppearancePreferencesProvider";
import { useNativeColumnLayoutMetrics } from "../../native/native-layout-metrics";
import { AssistantFaceButton } from "./AssistantFaceButton";
import { homeFaceBottom, HOME_FACE_AIR, HOME_FACE_SIZE } from "./homeFace.logic";
import { useAssistantFace } from "./useAssistantFace";

/**
 * `openThreadKey`: the thread open beside the list, whose header has the face. `selecting`: threads
 * are being picked, and the bottom of the list belongs to that.
 */
export function useForkHomeFace(
  noticeClearance: number,
  openThreadKey: string | null,
  selecting: boolean,
): { readonly clearance: number; readonly face: ReactNode } {
  const assistant = useAssistantFace();
  const insets = useSafeAreaInsets();
  const column = useNativeColumnLayoutMetrics();
  const workspace = useWorkspaceTabControls();
  const fabTop = use(FabTopContext);
  const floatingTabs = useAndroidFloatingTabs();
  const selectDetail = useSelectWorkspaceDetail();
  if (assistant === null || openThreadKey !== null || selecting) {
    return { clearance: 0, face: null };
  }
  const bottom = homeFaceBottom({
    android: Platform.OS === "android",
    safeBottom: column?.safeArea.bottom ?? insets.bottom,
    tabsClearance: workspace?.bottomClearance ?? 0,
    floatingTabs,
    fabTop: fabTop ?? 0,
    noticeClearance,
  });
  const { environmentId, threadId } = assistant.threadRef;
  return {
    clearance: bottom + HOME_FACE_SIZE + HOME_FACE_AIR,
    face: (
      <View
        pointerEvents="box-none"
        className="absolute"
        style={{ bottom, right: 16 + (column?.safeArea.right ?? insets.right) }}
      >
        <AssistantFaceButton
          assistant={assistant}
          size={HOME_FACE_SIZE}
          onPress={() =>
            selectDetail({
              name: "Thread",
              params: { environmentId: String(environmentId), threadId: String(threadId) },
            })
          }
        />
      </View>
    ),
  };
}
