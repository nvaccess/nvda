# Testing DPUB roles

According to the [document from the DAISY Consortium knowledge base](https://kb.daisy.org/publishing/docs/html/DPUB-aria/index.html)):

> The publishing roles are intended to improve the usability of publications both by providing assistive technologies (AT) with additional information about important structures and by ensuring that common publishing markup idioms are accessible.

DPUB roles provide semantic information about an HTML element when used in publishing. For example, a h1 in a digital book might be a part, a chapter, a glossary, etc. The correct semantics can be announced to the reader.

The purpose of this guide is to describe how to test how DPUB roles are reported by NVDA.

## 1. Setting DPUB Roles Level in NVDA Configuration

1. Open the Document Formatting dialog (`NVDA+control+d`).
1. Select a level to report DPUB roles.
1. Press OK to close the dialog and accept the desired level.

Alternatively, assign a gesture to the DPUB level command from the Input Gestures dialog.

## 2. Using the DPUB Roles Testing Material

Download the [epub or XHTML 2026 documentation to test DPUB roles](https://github.com/daisy/transitiontoepub/tree/main/DPUB-aria-testing/content).
Note: the 2026 are the latest versions. If you download the .epub, you will need an EPUB reading system, such as [Thorium for Windows](https://www.thoriumreader.com/en/download/) to read the file.
If you choose the .xhtml version, you will test in Chrome or Edge.

Let us assume you will first test in the Chrome or Edge browser.
You have downloaded  [DPUB-aria-testing-2026.xhtml](https://github.com/daisy/transitiontoepub/blob/main/DPUB-aria-testing/content/DPUB-aria-testing-2026.xhtml).

This file is designed to be used for testing and to explain the DPUB ARIA values and their priorities.
Read through this file to become familiar with the values and the priorities.

This NVDA feature enables NVDA to announce additional information based on DPUB-ARIA roles encountered while reading and navigating digital publications.

Each supported role has an assigned announcement priority.
Users can control the amount of additional information announced by selecting one of four settings:

* None: No additional DPUB-ARIA role announcements.
* Some: Announce critical and essential priority roles.
* Most: Announce critical, essential, and medium priority roles.
* All: Announce all supported DPUB-ARIA roles, including low-priority roles.

The purpose of testing is to verify that NVDA announces the appropriate information for each setting, suppresses announcements that should not occur, and continues to support normal reading and navigation.

## 3. Testing

### 3.1. Before Beginning:

1. Install or launch the NVDA build containing the proposed feature.
1. Follow the provided instructions to enable DPUB-ARIA role announcements.
1. Open the supplied test document containing examples of the supported DPUB-ARIA roles.
1. Locate the NVDA setting that controls the level of DPUB-ARIA announcements.
1. Familiarize yourself with the four settings: None, Some, Most, and All.

The test document includes examples of the supported roles and should be used to verify the announcements produced by NVDA.

### 3.2. Understanding the Expected Behavior

The announcement settings are cumulative.

Selecting a higher announcement level should include all announcements available at lower levels.

| Role priority | None | Some | Most | All |
| --- | --- | --- | --- | --- |
| Critical | No | Yes | Yes | Yes |
| Essential | No | Yes | Yes | Yes |
| Medium | No | No | Yes | Yes |
| Low | No | No | No | Yes |

Important: A role should only produce its additional announcement when the selected setting includes that role's priority.

For example, a role assigned medium priority should be announced with Most and All, but not with Some or None.

The precise wording of each announcement should match the expected announcement defined for that role.

### 3.3. Testing Each Announcement Setting

#### 3.3.1. Test 1: None

Objective: Verify that additional DPUB-ARIA announcements are completely suppressed.

1. Set the announcement level to None.
1. Navigate through the entire test document.
1. Visit examples of critical, essential, medium, and low-priority roles.
1. Listen for additional DPUB-ARIA announcements.

Expected results:

* No additional DPUB-ARIA role announcements are made.
* Ordinary document content continues to be announced.
* Normal navigation remains functional.

Pass criteria: No additional DPUB-ARIA announcements occur for any priority category.

#### 3.3.2. Test 2: Some

Objective: Verify that only critical and essential priority roles produce additional announcements.

1. Set the announcement level to Some.
1. Navigate through the test document.
1. Locate examples of critical and essential roles.
1. Verify that NVDA announces the additional information.
1. Locate examples of medium and low-priority roles.
1. Verify that NVDA does not announce their additional information.

Expected results:

* Critical roles are announced.
* Essential roles are announced.
* Medium-priority roles are not announced.
* Low-priority roles are not announced.

Pass criteria: All critical and essential announcements occur, and no medium or low-priority announcements occur.

#### 3.3.3. Test 3: Most

Objective: Verify that critical, essential, and medium-priority roles produce additional announcements.

1. Set the announcement level to Most.
1. Navigate through the test document.
1. Verify announcements for critical roles.
1. Verify announcements for essential roles.
1. Verify announcements for medium-priority roles.
1. Verify that low-priority roles do not produce additional announcements.

Expected results:

* Critical roles are announced.
* Essential roles are announced.
* Medium-priority roles are announced.
* Low-priority roles are not announced.

Pass criteria: All critical, essential, and medium-priority announcements occur, and no low-priority announcements occur.

#### 3.3.4. Test 4: All

Objective: Verify that every supported DPUB-ARIA role produces its expected additional announcement.

1. Set the announcement level to All.
1. Navigate through the entire test document.
1. Examine every DPUB-ARIA role example.
1. Verify that NVDA announces the expected additional information.

Expected results:

* Critical roles are announced.
* Essential roles are announced.
* Medium-priority roles are announced.
* Low-priority roles are announced.

Pass criteria: Every supported DPUB-ARIA role produces its expected announcement.

### 3.4. Verifying Announcement Accuracy

In addition to checking whether announcements occur, verify their accuracy.

For each role:

1. Identify the DPUB-ARIA role being tested.
1. Determine its assigned priority.
1. Determine the expected announcement.
1. Select a setting that includes the role's priority.
1. Navigate to the role in the test document.
1. Compare NVDA's announcement with the expected wording.

For example:

DPUB-ARIA role: doc-glossref

Expected announcement: "glossary reference"

Verify that:

* NVDA announces "glossary reference" when the selected setting includes the role's priority.
* NVDA does not make that additional announcement when the selected setting excludes the role's priority.
* The announcement is pronounced correctly.
* The announcement occurs at an appropriate point during navigation.
* The announcement does not obscure or replace the actual document content.

Note: The announcement settings at which doc-glossref should be announced depend on its assigned priority in the proposed implementation.

### 3.5. Testing Navigation and Reading Behavior

Testers should verify that the feature behaves appropriately during different reading activities.

Where supported by the application and document format, test the following.

#### 3.5.1. Arrow-key navigation

Navigate through examples using the Up and Down Arrow keys.

Verify that:

* Appropriate additional announcements occur.
* Announcements do not repeat unnecessarily.
* Document content remains understandable.

#### 3.5.2. Continuous Reading

Use NVDA's Say All command to read through several examples.

Verify that:

* Appropriate additional announcements occur during continuous reading.
* Announcements do not interrupt or disrupt the reading experience.
* The order of announcements and document content is understandable.

#### 3.5.3. Structural Navigation

Use available navigation commands to move between document structures.
For example, single letter navigation using `h` should take you to the examples.

Verify that:

* Appropriate DPUB-ARIA announcements occur.
* Navigation remains predictable.
* Announcements are not duplicated unnecessarily.

#### 3.5.4. Repeated Navigation

Navigate away from a role and return to it.

Verify that:

* Announcements remain consistent.
* Returning to the same role does not produce unexpected behavior.

### 3.6. Testing Changes Between Announcement Levels

Objective: Verify that changes to the announcement setting take effect correctly.

* Begin with None and verify that additional announcements are suppressed.
* Change to Some and verify that critical and essential announcements become available.
* Change to Most and verify that medium-priority announcements become available.
* Change to All and verify that low-priority announcements become available.
* Change from All back to None.
* Verify that all additional DPUB-ARIA announcements are suppressed again.

Expected result:

* Each change immediately produces the behavior associated with the selected setting, without requiring additional action unless the feature documentation specifies otherwise.

### 3.7. Testing for Unintended Behavior

While testing, watch for the following problems:

* A role is announced at an incorrect priority level.
* An expected announcement is missing.
* The announcement uses incorrect terminology.
* An announcement is repeated unnecessarily.
* An announcement occurs at an inappropriate point.
* Ordinary document content is omitted or interrupted.
* Changing the announcement setting produces inconsistent results.
* NVDA becomes noticeably slower when additional announcements are enabled.
* A role without an assigned DPUB-ARIA announcement produces unexpected additional information.

Report any such behavior, even if the primary priority tests pass.

## 4. Evaluating the User Experience

In addition to verifying technical correctness, please consider the following questions:

* Are the additional announcements helpful in understanding the document?
* Do the announcements occur at appropriate times?
* Are the announcements concise and understandable?
* Does the Some setting provide an appropriate minimum level of information?
* Does the Most setting provide a useful balance between additional information and reading efficiency?
* Does the All setting provide useful additional information, or does it become unnecessarily verbose?
* Are any roles assigned to an inappropriate priority category?
* Are there announcements whose wording should be improved?
* Which announcement setting would you prefer for everyday reading?

Feedback about priority assignments is particularly valuable because the usefulness of an announcement may depend on the type of document being read.

## 5. Reporting Test Results

Please report problems and observations in the issue [Add support for ARIA DPub roles](https://github.com/nvaccess/nvda/issues/20877).

For each problem, include:

* NVDA version/build:
* Application version:
* DPUB-ARIA role:
* Assigned priority:
* Selected announcement setting:
* Expected announcement or behavior:
* Actual announcement or behavior:
* Steps to reproduce:

When possible, identify the specific example in the test document where the problem occurred.

Please also report any roles that you believe should have a different priority or a different announcement.
